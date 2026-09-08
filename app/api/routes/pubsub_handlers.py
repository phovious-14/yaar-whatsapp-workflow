"""Pub/Sub push subscription endpoints.

In production, Cloud Pub/Sub replaces Redis/RQ workers. Push subscriptions
deliver messages to these HTTP endpoints, which process them inline and
return 200 OK to acknowledge. Non-2xx responses trigger Pub/Sub retry.
"""

import base64
import json

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.gcp_auth import verify_gcp_oidc_token

from app.core.config import settings
from app.core.database import get_session
from app.core.phone import normalize_phone
from app.models.message_log import MessageDirection, MessageLog, MessageProviderStatus
from app.services.outbox import deliver_pending_outbox, queue_workflow_responses
from app.services.mobile_push import dispatch_mobile_pushes
from app.services.workflow_orchestrator import WorkflowOrchestrator
from app.cloud.cloud_tasks_service import CloudTasksService
from app.services.whatsapp_routing_registry import whatsapp_routing_registry

router = APIRouter()
logger = structlog.get_logger(__name__)


def _decode_pubsub_envelope(envelope: dict) -> dict:
    """Extract and decode the base64 JSON payload from a Pub/Sub push message."""
    message = envelope.get("message", {})
    data = message.get("data", "")
    if not data:
        return {}
    try:
        decoded = json.loads(base64.b64decode(data, validate=True))
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        logger.warning("pubsub_invalid_message_data", error=type(exc).__name__)
        raise HTTPException(status_code=400, detail="Invalid Pub/Sub message data") from exc
    if not isinstance(decoded, dict):
        raise HTTPException(status_code=400, detail="Pub/Sub message must be an object")
    return decoded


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
    """Persist a successfully processed inbound message for audit trail."""
    session.add(
        MessageLog(
            direction=MessageDirection.inbound,
            provider_message_id=message.get("provider_message_id"),
            provider_status=MessageProviderStatus.received,
            from_phone=normalize_phone(message.get("from_phone"), settings.default_country_code),
            source_environment=message.get("routing_environment") or settings.app_env,
            message_type=message.get("message_type") or "unknown",
            body_text=message.get("body_text"),
            payload_json=message.get("raw") or {},
            processed=True,
        )
    )


def _schedule_whatsapp_window_reminder(message: dict) -> None:
    if settings.app_primary_channel:
        return
    provider_message_id = message.get("provider_message_id")
    phone = message.get("from_phone")
    if not provider_message_id or not phone:
        return
    CloudTasksService().schedule_whatsapp_window_reminder(phone, provider_message_id)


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

    routed_environment = message.get("routing_environment")
    if routed_environment and routed_environment != settings.app_env:
        logger.warning(
            "pubsub_skip_wrong_environment",
            provider_message_id=message.get("provider_message_id"),
            from_phone=message.get("from_phone"),
            routed_environment=routed_environment,
            runtime_environment=settings.app_env,
        )
        return {"status": "wrong_environment"}

    # Legacy/manual events may not carry the ingress decision. Re-check those
    # only; stamped events retain their original ownership across queue delays.
    if settings.app_env == "production" and not routed_environment:
        decision = await whatsapp_routing_registry.decision_for_phone(
            session,
            message.get("from_phone"),
        )
        if decision != "production":
            logger.warning(
                "pubsub_skip_nonproduction_message",
                provider_message_id=message.get("provider_message_id"),
                from_phone=message.get("from_phone"),
                routing_state=decision,
            )
            return {"status": f"{decision}_routed_elsewhere"}

    if await _message_already_processed(session, message):
        await deliver_pending_outbox(session, message.get("provider_message_id"))
        _schedule_whatsapp_window_reminder(message)
        logger.info("pubsub_skip_duplicate", provider_message_id=message.get("provider_message_id"))
        return {"status": "duplicate"}

    workflow = await WorkflowOrchestrator().handle_inbound_message(session, message)
    await _log_inbound_message(session, message)
    if workflow.handled and message.get("provider_message_id"):
        queue_workflow_responses(
            session,
            workflow,
            message.get("from_phone", ""),
            message["provider_message_id"],
        )
    await session.commit()

    if workflow.handled and message.get("provider_message_id"):
        # Mobile is an independent delivery channel. Dispatch it before WhatsApp
        # so a closed session window or Meta template failure cannot block an
        # approved supplier from receiving the lead in the app.
        await dispatch_mobile_pushes(session, workflow.mobile_push_messages)
        await deliver_pending_outbox(session, message["provider_message_id"])

    try:
        _schedule_whatsapp_window_reminder(message)
    except Exception as exc:
        logger.exception("whatsapp_window_reminder_schedule_failed")
        raise HTTPException(status_code=503, detail="WhatsApp reminder scheduling failed") from exc

    return {"status": "ok"}
