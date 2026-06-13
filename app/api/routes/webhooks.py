from fastapi import APIRouter, Depends, HTTPException, Query, Request, Header
from fastapi.responses import PlainTextResponse
from sqlalchemy.ext.asyncio import AsyncSession
import structlog
import json

from app.core.config import settings
from app.core.database import get_session
from app.core.queue import inbound_queue
from app.core.security import verify_meta_signature
from app.models.message_log import MessageLog
from app.services.webhook_parser import parse_status_updates, parse_whatsapp_messages

router = APIRouter()
logger = structlog.get_logger(__name__)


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

    # Verify signature if whatsapp_app_secret is configured
    if settings.whatsapp_app_secret:
        if not verify_meta_signature(body, x_hub_signature_256, settings.whatsapp_app_secret):
            logger.warning("webhook_signature_verification_failed", signature=x_hub_signature_256)
            raise HTTPException(status_code=403, detail="Invalid signature")

    payload = json.loads(body.decode("utf-8"))
    messages = parse_whatsapp_messages(payload)
    statuses = parse_status_updates(payload)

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

    # Match Meta status callbacks to the original outbound message log.
    message_log = (
        await session.execute(
            select(MessageLog).where(MessageLog.provider_message_id == status.get("provider_message_id"))
        )
    ).scalar_one_or_none()
    if message_log:
        message_log.provider_status = status.get("status", message_log.provider_status)
        message_log.payload_json = {**message_log.payload_json, "latest_status": status.get("raw", {})}
