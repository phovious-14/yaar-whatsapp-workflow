from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.phone import phone_lookup_values
from app.models.message_log import MessageDirection, MessageLog
from app.services.whatsapp_client import WhatsAppClient


WINDOW_DURATION = timedelta(hours=24)


class WhatsAppWindowClosedError(RuntimeError):
    pass


async def latest_inbound_message(
    session: AsyncSession,
    phone: str,
) -> MessageLog | None:
    return (
        await session.execute(
            select(MessageLog)
            .where(
                MessageLog.phone.in_(phone_lookup_values(phone, settings.default_country_code)),
                MessageLog.direction == MessageDirection.inbound,
            )
            .order_by(MessageLog.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def customer_service_window_open(
    last_inbound_at: datetime | None,
    *,
    now: datetime | None = None,
) -> bool:
    if not last_inbound_at:
        return False
    current = now or datetime.now(UTC)
    inbound = last_inbound_at
    if inbound.tzinfo is None:
        inbound = inbound.replace(tzinfo=UTC)
    return timedelta(0) <= current - inbound < WINDOW_DURATION


def activity_template_components(summary: str) -> list[dict]:
    compact = " ".join(summary.split())[:500]
    return [
        {
            "type": "body",
            "parameters": [{"type": "text", "text": compact or "Your Yaar workspace has an update."}],
        }
    ]


async def send_window_safe(
    session: AsyncSession,
    client: WhatsAppClient,
    phone: str,
    summary: str,
    send_session_message: Callable[[], Awaitable[dict]],
) -> tuple[dict, bool]:
    inbound = await latest_inbound_message(session, phone)
    if customer_service_window_open(inbound.created_at if inbound else None):
        return await send_session_message(), False

    try:
        response = await client.send_template(
            phone,
            settings.whatsapp_activity_template_name,
            settings.whatsapp_activity_template_language,
            activity_template_components(summary),
        )
    except Exception as exc:
        raise WhatsAppWindowClosedError(
            "The customer-service window is closed and the approved activity template could not be sent"
        ) from exc
    return response, True
