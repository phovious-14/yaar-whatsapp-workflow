import copy
import hashlib
import hmac
import json
from datetime import UTC, datetime

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Header
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.core.config import settings
from app.core.database import get_session
from app.core.queue import inbound_queue
from app.core.security import verify_meta_signature
from app.models.message_log import MessageDirection, MessageLog, MessageProviderStatus
from app.services.webhook_parser import parse_status_updates, parse_whatsapp_messages
from app.services.whatsapp_routing_registry import (
    RoutingRegistryUnavailable,
    whatsapp_routing_registry,
)

router = APIRouter()
logger = structlog.get_logger(__name__)


def _filter_payload_events(
    payload: dict,
    *,
    message_numbers: set[str],
    invert_messages: bool = False,
    status_numbers: set[str] | None = None,
    include_all_statuses: bool = False,
) -> dict:
    """Select message and status events without changing the original Meta payload."""
    filtered = copy.deepcopy(payload)
    entries = []
    for entry in filtered.get("entry", []):
        changes = []
        for change in entry.get("changes", []):
            value = change.get("value", {})
            messages = value.get("messages", [])
            statuses = value.get("statuses", [])
            selected_messages = [
                message for message in messages
                if (
                    str(message.get("from") or "").strip().lstrip("+") in message_numbers
                ) != invert_messages
            ]
            selected_statuses = statuses if include_all_statuses else [
                status
                for status in statuses
                if str(status.get("recipient_id") or "").strip().lstrip("+")
                in (status_numbers or set())
            ]
            if not selected_messages and not selected_statuses:
                continue
            value["messages"] = selected_messages
            value["statuses"] = selected_statuses
            if "contacts" in value:
                selected_phones = {
                    message.get("from") for message in selected_messages
                }
                value["contacts"] = [
                    contact for contact in value["contacts"]
                    if contact.get("wa_id") in selected_phones
                ]
            change["value"] = value
            changes.append(change)
        if changes:
            entry["changes"] = changes
            entries.append(entry)
    filtered["entry"] = entries
    return filtered


def _payload_has_events(payload: dict) -> bool:
    return any(
        change.get("value", {}).get("messages")
        or change.get("value", {}).get("statuses")
        for entry in payload.get("entry", [])
        for change in entry.get("changes", [])
    )


async def _forward_to_staging(payload: dict) -> None:
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = None
    if settings.whatsapp_app_secret:
        digest = hmac.new(settings.whatsapp_app_secret.encode(), body, hashlib.sha256).hexdigest()
        signature = f"sha256={digest}"
    headers = {"Content-Type": "application/json", "X-Yaar-Routed-From": "production"}
    if signature:
        headers["X-Hub-Signature-256"] = signature
    url = f"{settings.staging_webhook_url.rstrip('/')}/api/v1/webhooks/whatsapp"
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(url, content=body, headers=headers)
    if response.status_code >= 300:
        logger.error("staging_webhook_forward_failed", status=response.status_code, response=response.text[:300])
        raise HTTPException(status_code=502, detail="Staging webhook forwarding failed")
    logger.info("staging_webhook_forwarded")


async def _log_quarantined_messages(session: AsyncSession, payload: dict) -> int:
    messages = parse_whatsapp_messages(payload)
    logged = 0
    for message in messages:
        provider_message_id = message.get("provider_message_id")
        if provider_message_id:
            existing = (
                await session.execute(
                    select(MessageLog.id).where(
                        MessageLog.provider_message_id == provider_message_id
                    )
                )
            ).scalar_one_or_none()
            if existing:
                continue
        session.add(
            MessageLog(
                direction=MessageDirection.inbound,
                provider_message_id=provider_message_id,
                provider_status=MessageProviderStatus.received,
                from_phone=message.get("from_phone"),
                source_environment="production",
                message_type=message.get("message_type") or "unknown",
                body_text=message.get("body_text"),
                payload_json=message.get("raw") or {},
                processed=False,
                error_message="whatsapp_test_route_quarantined",
            )
        )
        logged += 1
    if logged:
        logger.warning("whatsapp_quarantined_messages", message_count=logged)
    return logged


@router.get("/whatsapp")
async def verify_whatsapp_webhook(
    hub_mode: str | None = Query(None, alias="hub.mode"),
    hub_challenge: str | None = Query(None, alias="hub.challenge"),
    hub_verify_token: str | None = Query(None, alias="hub.verify_token"),
) -> PlainTextResponse:
    # Meta calls this once when you configure the webhook callback URL.
    if hub_mode == "subscribe" and hub_verify_token == settings.whatsapp_verify_token and hub_challenge:
        return PlainTextResponse(hub_challenge)
    raise HTTPException(status_code=403, detail="Invalid verification token")


@router.post("/whatsapp")
async def receive_whatsapp_webhook(
    request: Request,
    x_hub_signature_256: str | None = Header(None, alias="X-Hub-Signature-256"),
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    body = await request.body()
    if len(body) > settings.max_webhook_body_bytes:
        raise HTTPException(status_code=413, detail="Webhook payload too large")

    # Verify signature if whatsapp_app_secret is configured
    if settings.whatsapp_app_secret:
        if not verify_meta_signature(body, x_hub_signature_256, settings.whatsapp_app_secret):
            logger.warning("webhook_signature_verification_failed", signature=x_hub_signature_256)
            raise HTTPException(status_code=403, detail="Invalid signature")

    payload = json.loads(body.decode("utf-8"))

    # Production is the single Meta callback. Route the allowlisted test phones
    # to staging before publishing any production workflow events.
    if settings.app_env == "production" and settings.staging_webhook_url:
        try:
            routing = await whatsapp_routing_registry.snapshot(session)
        except RoutingRegistryUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        staging_payload = _filter_payload_events(
            payload,
            message_numbers=set(routing.staging_numbers),
            status_numbers=set(routing.status_staging_numbers),
        )
        if _payload_has_events(staging_payload):
            await _forward_to_staging(staging_payload)
        quarantined_payload = _filter_payload_events(
            payload,
            message_numbers=set(routing.quarantined_numbers),
            status_numbers=set(),
        )
        await _log_quarantined_messages(session, quarantined_payload)
        payload = _filter_payload_events(
            payload,
            message_numbers=set(routing.staging_numbers | routing.quarantined_numbers),
            invert_messages=True,
            include_all_statuses=True,
        )

    messages = parse_whatsapp_messages(payload)
    statuses = parse_status_updates(payload)
    for message in messages:
        message["routing_environment"] = settings.app_env

    logger.info("whatsapp_webhook_received", message_count=len(messages), status_count=len(statuses))

    # Acknowledge quickly by pushing inbound messages into Redis or Pub/Sub instead of doing AI work here.
    for message in messages:
        if settings.use_pubsub:
            logger.info(
                "pubsub_publish_inbound_message",
                provider_message_id=message.get("provider_message_id"),
                from_phone=message.get("from_phone"),
                message_type=message.get("message_type"),
            )
            from app.cloud.pubsub_service import PubSubService
            PubSubService().publish_whatsapp_inbound(message)
        else:
            logger.info(
                "enqueue_inbound_message",
                provider_message_id=message.get("provider_message_id"),
                from_phone=message.get("from_phone"),
                message_type=message.get("message_type"),
            )
            inbound_queue.enqueue("app.workers.tasks.process_inbound_message", message)

    # Delivery/read/failed statuses can be stored immediately because they are cheap.
    for status in statuses:
        logger.info(
            "whatsapp_status_update",
            provider_message_id=status.get("provider_message_id"),
            status=status.get("status"),
            recipient_id=status.get("recipient_id"),
        )
        await _update_message_status(session, status)

    await session.commit()
    return {"status": "accepted"}


async def _update_message_status(session: AsyncSession, status: dict) -> None:
    from sqlalchemy import select
    from sqlalchemy.orm.attributes import flag_modified

    from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus

    # Match Meta status callbacks to the original outbound message log.
    provider_message_id = status.get("provider_message_id")
    provider_status = status.get("status")
    message_log = (
        await session.execute(
            select(MessageLog).where(MessageLog.provider_message_id == provider_message_id)
        )
    ).scalar_one_or_none()
    if message_log:
        message_log.provider_status = provider_status or message_log.provider_status
        message_log.payload_json = {**message_log.payload_json, "latest_status": status.get("raw", {})}

    if not provider_message_id:
        return
    route = (
        await session.execute(
            select(InquirySupplierRoute).where(
                InquirySupplierRoute.metadata_json["provider_message_id"].astext == provider_message_id
            )
        )
    ).scalar_one_or_none()
    if not route:
        return

    metadata = dict(route.metadata_json or {})
    metadata["delivery_status"] = provider_status or metadata.get("delivery_status")
    metadata["latest_delivery_status"] = status.get("raw", {})
    if provider_status == MessageProviderStatus.failed:
        errors = (status.get("raw") or {}).get("errors") or []
        first_error = errors[0] if errors else {}
        route.last_error = str(
            first_error.get("title")
            or first_error.get("message")
            or "WhatsApp delivery failed"
        )[:1000]
        if route.status not in {
            InquirySupplierRouteStatus.replied,
            InquirySupplierRouteStatus.declined,
            InquirySupplierRouteStatus.expired,
        }:
            route.status = InquirySupplierRouteStatus.failed
    elif provider_status in {
        MessageProviderStatus.sent,
        MessageProviderStatus.delivered,
        MessageProviderStatus.read,
    } and route.status in {
        InquirySupplierRouteStatus.queued,
        InquirySupplierRouteStatus.failed,
    }:
        route.status = InquirySupplierRouteStatus.sent
        route.sent_at = route.sent_at or datetime.now(UTC)
        route.last_error = None
    route.metadata_json = metadata
    flag_modified(route, "metadata_json")
