"""Pub/Sub push subscription endpoints.

In production, Cloud Pub/Sub replaces Redis/RQ workers. Push subscriptions
deliver messages to these HTTP endpoints, which process them inline and
return 200 OK to acknowledge. Non-2xx responses trigger Pub/Sub retry.
"""

import base64
import json

import structlog
from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.gcp_auth import verify_gcp_oidc_token

from app.core.config import settings
from app.core.database import get_session
from app.models.message_log import MessageDirection, MessageLog, MessageProviderStatus
from app.services.whatsapp_client import WhatsAppClient
from app.services.workflow_orchestrator import WorkflowOrchestrator

router = APIRouter()
logger = structlog.get_logger(__name__)


def _decode_pubsub_envelope(envelope: dict) -> dict:
    """Extract and decode the base64 JSON payload from a Pub/Sub push message."""
    message = envelope.get("message", {})
    data = message.get("data", "")
    if not data:
        return {}
    return json.loads(base64.b64decode(data))


def _is_staging_phone(phone: str | None) -> bool:
    if not phone:
        return False
    staging_numbers = {
        value.strip().lstrip("+")
        for value in settings.staging_test_numbers.split(",")
        if value.strip()
    }
    return phone.strip().lstrip("+") in staging_numbers


async def _message_already_processed(session: AsyncSession, message: dict) -> bool:
    """Idempotency check — Meta can retry webhooks and Pub/Sub can redeliver."""
    provider_message_id = message.get("provider_message_id")
    if not provider_message_id:
        return False
    existing = (
        await session.execute(
            select(MessageLog.id).where(
                MessageLog.provider_message_id == provider_message_id,
                MessageLog.direction == MessageDirection.inbound,
            )
        )
    ).scalar_one_or_none()
    return existing is not None


async def _log_inbound_message(session: AsyncSession, message: dict) -> None:
    """Persist inbound message for audit trail."""
    session.add(
        MessageLog(
            direction=MessageDirection.inbound,
            provider_message_id=message.get("provider_message_id"),
            provider_status=MessageProviderStatus.received,
            from_phone=message.get("from_phone"),
            message_type=message.get("message_type") or "unknown",
            body_text=message.get("body_text"),
            payload_json=message.get("raw") or {},
        )
    )


async def _send_workflow_responses(workflow, from_phone: str) -> None:
    """Send outbound WhatsApp messages inline (no RQ queue in production)."""
    client = WhatsAppClient()

    # Send extra outbound messages (supplier notifications, etc.)
    for outbound in workflow.extra_outbound_messages or []:
        try:
            if outbound.location_request:
                await client.request_location(outbound.to_phone, outbound.body)
            elif outbound.interaction:
                interaction = outbound.interaction
                if hasattr(interaction, "rows") and interaction.rows:
                    await client.send_list(
                        outbound.to_phone,
                        interaction.body,
                        interaction.list_button_text or "Choose",
                        interaction.rows,
                    )
                elif hasattr(interaction, "buttons") and interaction.buttons:
                    await client.send_reply_buttons(
                        outbound.to_phone,
                        interaction.body,
                        interaction.buttons,
                    )
                else:
                    await client.send_text(outbound.to_phone, interaction.body)
            else:
                await client.send_text(outbound.to_phone, outbound.body)
        except Exception:
            logger.exception("pubsub_outbound_send_failed", to_phone=outbound.to_phone)

    # Send primary response
    if workflow.response_location_request:
        try:
            await client.request_location(from_phone, workflow.response_location_request)
        except Exception:
            fallback = (
                f"{workflow.response_location_request}\n\n"
                "How to send it:\n1. Tap attach/paperclip or +\n"
                "2. Tap Location\n3. Tap Send your current location"
            )
            try:
                await client.send_text(from_phone, fallback)
            except Exception:
                logger.exception("pubsub_location_fallback_failed", to_phone=from_phone)
        return

    if workflow.response_interaction:
        interaction = workflow.response_interaction
        try:
            if hasattr(interaction, "rows") and interaction.rows:
                await client.send_list(
                    from_phone,
                    interaction.body,
                    interaction.list_button_text or "Choose",
                    interaction.rows,
                )
            else:
                await client.send_reply_buttons(
                    from_phone,
                    interaction.body,
                    interaction.buttons or [],
                )
        except Exception:
            # Fall back to plain text
            try:
                await client.send_text(from_phone, interaction.body)
            except Exception:
                logger.exception("pubsub_interactive_fallback_failed", to_phone=from_phone)
        return

    if workflow.response_text:
        try:
            await client.send_text(from_phone, workflow.response_text)
        except Exception:
            logger.exception("pubsub_text_send_failed", to_phone=from_phone)


@router.post("/inbound-message", dependencies=[Depends(verify_gcp_oidc_token)])
async def handle_inbound_push(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """Process inbound WhatsApp message delivered via Pub/Sub push subscription.

    Replaces the RQ ``process_inbound_message`` worker task in production.
    """
    envelope = await request.json()
    message = _decode_pubsub_envelope(envelope)

    if not message:
        logger.warning("pubsub_empty_message")
        return {"status": "ignored"}

    logger.info(
        "pubsub_inbound_message",
        provider_message_id=message.get("provider_message_id"),
        from_phone=message.get("from_phone"),
        message_type=message.get("message_type"),
    )

    # Defense in depth: stale subscriptions, retries, or manual publishes must
    # never let a staging test phone mutate the production database.
    if settings.app_env == "production" and _is_staging_phone(message.get("from_phone")):
        logger.warning(
            "pubsub_skip_staging_message",
            provider_message_id=message.get("provider_message_id"),
            from_phone=message.get("from_phone"),
        )
        return {"status": "staging_routed_elsewhere"}

    if await _message_already_processed(session, message):
        logger.info("pubsub_skip_duplicate", provider_message_id=message.get("provider_message_id"))
        return {"status": "duplicate"}

    workflow = await WorkflowOrchestrator().handle_inbound_message(session, message)
    await _log_inbound_message(session, message)
    await session.commit()

    if workflow.handled:
        await _send_workflow_responses(workflow, message.get("from_phone", ""))

    return {"status": "ok"}
