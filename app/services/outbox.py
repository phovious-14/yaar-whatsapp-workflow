from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.core.config import settings
from app.core.phone import normalize_phone
from app.models.message_log import MessageDirection, MessageLog, MessageProviderStatus
from app.models.outbox import OutboundMessageOutbox, OutboxStatus
from app.schemas.interaction import ListRow, ReplyButton
from app.services.whatsapp_client import WhatsAppClient
from app.services.whatsapp_window import WhatsAppWindowClosedError, send_window_safe


logger = structlog.get_logger(__name__)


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
    for outbound in workflow.extra_outbound_messages or []:
        if outbound.location_request:
            kind = "location_request"
            payload = {}
        elif outbound.interaction:
            payload = interaction_payload(outbound.interaction)
            if payload["cta_url"]:
                kind = "interactive_cta_url"
            else:
                kind = "interactive_list" if payload["rows"] else "interactive_buttons"
        else:
            kind = "text"
            payload = {}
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
        if payload["cta_url"]:
            kind = "interactive_cta_url"
        else:
            kind = "interactive_list" if payload["rows"] else "interactive_buttons"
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


async def _send_outbox_message(
    session: AsyncSession,
    client: WhatsAppClient,
    item: OutboundMessageOutbox,
) -> tuple[dict, str]:
    if item.source_environment and item.source_environment != settings.app_env:
        raise RuntimeError(
            f"Outbox item belongs to {item.source_environment}, not {settings.app_env}"
        )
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
    for item in items:
        try:
            response, delivered_type = await _send_outbox_message(session, client, item)
            provider_message_id = response.get("messages", [{}])[0].get("id")
            item.status = OutboxStatus.sent
            item.provider_message_id = provider_message_id
            item.last_error = None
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
            item.attempts += 1
            item.last_error = str(exc)[:1000]
            await session.commit()
            logger.exception(
                "outbox_delivery_failed",
                outbox_id=item.id,
                attempts=item.attempts,
            )
            raise
    return delivered
