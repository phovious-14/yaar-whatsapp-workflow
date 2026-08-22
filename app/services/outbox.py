from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.core.config import settings
from app.core.phone import normalize_phone
from app.models.message_log import MessageDirection, MessageLog, MessageProviderStatus
from app.models.outbox import OutboundMessageOutbox, OutboxStatus
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.user import Supplier, User
from app.schemas.interaction import ListRow, ReplyButton
from app.services.whatsapp_client import WhatsAppClient
from app.services.whatsapp_window import WhatsAppWindowClosedError, send_window_safe


logger = structlog.get_logger(__name__)


class InactiveSupplierError(RuntimeError):
    pass


def interaction_payload(interaction) -> dict:
    return {
        "buttons": [
            {"id": button.id, "title": button.title}
            for button in (getattr(interaction, "buttons", None) or [])
        ],
        "rows": [
            {
                "id": row.id,
                "title": row.title,
                "description": row.description,
            }
            for row in (getattr(interaction, "rows", None) or [])
        ],
        "list_button_text": getattr(interaction, "list_button_text", None) or "Choose",
        "cta_url": getattr(interaction, "cta_url", None),
        "cta_label": getattr(interaction, "cta_label", None) or "Open link",
    }


def queue_outbox_message(
    session: AsyncSession,
    *,
    source_message_id: str,
    index: int,
    to_phone: str,
    kind: str,
    body: str,
    payload: dict | None = None,
) -> None:
    session.add(
        OutboundMessageOutbox(
            dedupe_key=f"{source_message_id}:{index}",
            source_message_id=source_message_id,
            source_environment=settings.app_env,
            to_phone=normalize_phone(to_phone, settings.default_country_code),
            message_kind=kind,
            body_text=body,
            payload_json=payload or {},
        )
    )


def queue_workflow_responses(
    session: AsyncSession,
    workflow,
    from_phone: str,
    source_message_id: str,
) -> None:
    index = 0

    def queue_primary_response() -> None:
        nonlocal index
        if workflow.response_location_request:
            queue_outbox_message(
                session,
                source_message_id=source_message_id,
                index=index,
                to_phone=from_phone,
                kind="location_request",
                body=workflow.response_location_request,
            )
        elif workflow.response_interaction:
            payload = interaction_payload(workflow.response_interaction)
            kind = (
                "interactive_cta_url"
                if payload["cta_url"]
                else "interactive_list" if payload["rows"] else "interactive_buttons"
            )
            queue_outbox_message(
                session,
                source_message_id=source_message_id,
                index=index,
                to_phone=from_phone,
                kind=kind,
                body=workflow.response_interaction.body,
                payload=payload,
            )
        elif workflow.response_text:
            queue_outbox_message(
                session,
                source_message_id=source_message_id,
                index=index,
                to_phone=from_phone,
                kind="text",
                body=workflow.response_text,
            )
        else:
            return
        index += 1

    def queue_extra_responses() -> None:
        nonlocal index
        for outbound in workflow.extra_outbound_messages or []:
            if outbound.location_request:
                kind = "location_request"
                payload = {}
            elif outbound.interaction:
                payload = interaction_payload(outbound.interaction)
                kind = (
                    "interactive_cta_url"
                    if payload["cta_url"]
                    else "interactive_list" if payload["rows"] else "interactive_buttons"
                )
            else:
                kind = "text"
                payload = {}
            if outbound.route_id:
                payload = {**payload, "route_id": outbound.route_id}
            queue_outbox_message(
                session,
                source_message_id=source_message_id,
                index=index,
                to_phone=outbound.to_phone,
                kind=kind,
                body=outbound.body,
                payload=payload,
            )
            index += 1

    if workflow.response_first:
        queue_primary_response()
        queue_extra_responses()
    else:
        queue_extra_responses()
        queue_primary_response()


async def _send_outbox_message(
    session: AsyncSession,
    client: WhatsAppClient,
    item: OutboundMessageOutbox,
) -> tuple[dict, str]:
    if item.source_environment and item.source_environment != settings.app_env:
        raise RuntimeError(
            f"Outbox item belongs to {item.source_environment}, not {settings.app_env}"
        )
    inactive_supplier = (
        await session.execute(
            select(Supplier.id)
            .join(User, User.id == Supplier.user_id)
            .where(
                User.phone == normalize_phone(item.to_phone, settings.default_country_code),
                (Supplier.is_active.is_(False)) | (User.is_active.is_(False)),
            )
        )
    ).scalar_one_or_none()
    if inactive_supplier:
        raise InactiveSupplierError("Supplier is inactive; WhatsApp delivery suppressed")
    payload = item.payload_json or {}
    async def send_session_message() -> dict:
        if item.message_kind == "location_request":
            return await client.request_location(item.to_phone, item.body_text)
        if item.message_kind == "interactive_list":
            rows = [ListRow(**row) for row in payload.get("rows", [])]
            return await client.send_list(
                item.to_phone,
                item.body_text,
                payload.get("list_button_text") or "Choose",
                rows,
            )
        if item.message_kind == "interactive_cta_url":
            return await client.send_cta_url(
                item.to_phone,
                item.body_text,
                payload.get("cta_label") or "Open link",
                payload["cta_url"],
            )
        if item.message_kind == "interactive_buttons":
            buttons = [ReplyButton(**button) for button in payload.get("buttons", [])]
            return await client.send_reply_buttons(item.to_phone, item.body_text, buttons)
        return await client.send_text(item.to_phone, item.body_text)

    try:
        response, used_template = await send_window_safe(
            session,
            client,
            item.to_phone,
            item.body_text,
            send_session_message,
        )
        return response, "template" if used_template else item.message_kind
    except WhatsAppWindowClosedError:
        raise
    except Exception:
        if item.message_kind == "location_request":
            fallback = (
                f"{item.body_text}\n\nHow to send it:\n1. Tap attach/paperclip or +\n"
                "2. Tap Location\n3. Tap Send your current location"
            )
            return await client.send_text(item.to_phone, fallback), "text"
        if item.message_kind == "interactive_cta_url":
            fallback = (
                f"{item.body_text}\n\n"
                f"{payload.get('cta_label') or 'Open link'}: {payload.get('cta_url')}"
            )
            return await client.send_text(item.to_phone, fallback), "text"
        if item.message_kind in {"interactive_list", "interactive_buttons"}:
            choices = [
                f"- {button.get('title')}: reply {button.get('id')}"
                for button in payload.get("buttons", [])
            ]
            choices.extend(
                f"- {row.get('title')}: reply {row.get('id')}"
                for row in payload.get("rows", [])
            )
            fallback = item.body_text if not choices else f"{item.body_text}\n\n" + "\n".join(choices)
            return await client.send_text(item.to_phone, fallback), "text"
        raise


async def _update_route_delivery(
    session: AsyncSession,
    item: OutboundMessageOutbox,
    *,
    delivered: bool,
    error: str | None = None,
) -> None:
    route_id = (item.payload_json or {}).get("route_id")
    if not route_id:
        return
    route = await session.get(InquirySupplierRoute, route_id)
    if not route:
        return
    terminal = {
        InquirySupplierRouteStatus.replied,
        InquirySupplierRouteStatus.declined,
        InquirySupplierRouteStatus.expired,
    }
    metadata = dict(route.metadata_json or {})
    metadata["delivery_attempts"] = (item.attempts or 0) + (1 if delivered else 0)
    if delivered:
        if route.status not in terminal:
            route.status = InquirySupplierRouteStatus.sent
            route.sent_at = datetime.now(UTC)
            route.last_error = None
        metadata["provider_message_id"] = item.provider_message_id
        metadata["delivery_status"] = "accepted_by_whatsapp"
    else:
        if route.status not in terminal:
            route.status = InquirySupplierRouteStatus.failed
            route.sent_at = None
            route.last_error = error
        metadata["delivery_status"] = "failed"
    route.metadata_json = metadata


async def deliver_pending_outbox(session: AsyncSession, source_message_id: str) -> int:
    items = (
        await session.execute(
            select(OutboundMessageOutbox)
            .where(
                OutboundMessageOutbox.source_message_id == source_message_id,
                OutboundMessageOutbox.status == OutboxStatus.pending,
            )
            .order_by(OutboundMessageOutbox.created_at, OutboundMessageOutbox.id)
        )
    ).scalars().all()
    client = WhatsAppClient()
    delivered = 0
    transient_errors: list[Exception] = []
    for item in items:
        try:
            response, delivered_type = await _send_outbox_message(session, client, item)
            provider_message_id = response.get("messages", [{}])[0].get("id")
            item.status = OutboxStatus.sent
            item.provider_message_id = provider_message_id
            item.last_error = None
            await _update_route_delivery(session, item, delivered=True)
            session.add(
                MessageLog(
                    direction=MessageDirection.outbound,
                    provider_message_id=provider_message_id,
                    provider_status=MessageProviderStatus.sent,
                    to_phone=item.to_phone,
                    source_environment=settings.app_env,
                    message_type=delivered_type,
                    body_text=item.body_text,
                    payload_json=response,
                )
            )
            await session.commit()
            delivered += 1
        except Exception as exc:
            item.attempts = (item.attempts or 0) + 1
            item.last_error = str(exc)[:1000]
            await _update_route_delivery(session, item, delivered=False, error=item.last_error)
            permanent_failure = isinstance(
                exc,
                (WhatsAppWindowClosedError, InactiveSupplierError),
            )
            if permanent_failure:
                item.status = OutboxStatus.failed
                session.add(
                    MessageLog(
                        direction=MessageDirection.outbound,
                        provider_status=MessageProviderStatus.failed,
                        to_phone=item.to_phone,
                        source_environment=settings.app_env,
                        message_type=item.message_kind,
                        body_text=item.body_text,
                        payload_json={"error": item.last_error},
                        error_message=item.last_error,
                    )
                )
            else:
                transient_errors.append(exc)
            await session.commit()
            logger.exception(
                "outbox_delivery_failed",
                outbox_id=item.id,
                attempts=item.attempts,
            )
    if transient_errors:
        raise RuntimeError(
            f"{len(transient_errors)} outbound message(s) remain pending for retry"
        ) from transient_errors[0]
    return delivered
