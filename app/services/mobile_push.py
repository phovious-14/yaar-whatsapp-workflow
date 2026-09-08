from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from hashlib import sha1
from math import ceil
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.cloud_tasks_service import CloudTasksService
from app.core.config import settings
from app.core.phone import phone_lookup_values
from app.models.in_app_notification import InAppNotification
from app.models.user import Buyer, Supplier, User


logger = structlog.get_logger(__name__)
EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"
EXPO_RECEIPTS_URL = "https://exp.host/--/api/v2/push/getReceipts"


@dataclass(slots=True)
class MobilePushMessage:
    to_phone: str
    title: str
    body: str
    data: dict[str, Any]
    category: str = "operational"
    priority: str = "normal"
    event_key: str | None = None
    bypass_quiet_hours: bool = False


def notification_path(data: dict[str, Any]) -> str | None:
    explicit = data.get("path")
    if isinstance(explicit, str) and explicit.startswith("/"):
        return explicit
    persona = data.get("persona") or data.get("role")
    route_id = data.get("route_id") or data.get("routeId")
    inquiry_id = data.get("inquiry_id") or data.get("inquiryId")
    if persona == "supplier":
        return f"/supplier/lead/{route_id}" if route_id else "/supplier"
    if inquiry_id:
        return f"/buyer/request/{inquiry_id}"
    if data.get("event") == "support_response":
        return "/support"
    return None


async def persist_in_app_notification(
    session: AsyncSession,
    user: User,
    message: MobilePushMessage,
) -> InAppNotification:
    if message.event_key:
        existing = (
            await session.execute(
                select(InAppNotification).where(
                    InAppNotification.event_key == message.event_key
                )
            )
        ).scalar_one_or_none()
        if existing:
            return existing
    data = dict(message.data)
    path = notification_path(data)
    if path:
        data["path"] = path
    notification = InAppNotification(
        user_id=user.id,
        event_key=message.event_key,
        title=message.title,
        body=message.body,
        category=message.category,
        priority=message.priority,
        data_json=data,
    )
    session.add(notification)
    await session.flush()
    return notification


def is_expo_push_token(value: object) -> bool:
    token = str(value or "").strip()
    return (
        (token.startswith("ExpoPushToken[") or token.startswith("ExponentPushToken["))
        and token.endswith("]")
        and 20 <= len(token) <= 512
    )


def _expo_headers() -> dict[str, str]:
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if settings.expo_access_token:
        headers["Authorization"] = f"Bearer {settings.expo_access_token}"
    return headers


def _parse_clock(value: str, fallback: time) -> time:
    try:
        hour, minute = value.split(":", 1)
        return time(hour=int(hour), minute=int(minute))
    except (AttributeError, TypeError, ValueError):
        return fallback


def quiet_hours_delay_minutes(metadata: dict, *, now: datetime | None = None) -> int:
    if metadata.get("quiet_hours_enabled", True) is False:
        return 0
    timezone_name = str(metadata.get("notification_timezone") or "Asia/Kolkata")
    try:
        timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError:
        timezone = ZoneInfo("Asia/Kolkata")
    current = (now or datetime.now(UTC)).astimezone(timezone)
    start = _parse_clock(str(metadata.get("quiet_hours_start") or "21:00"), time(21, 0))
    end = _parse_clock(str(metadata.get("quiet_hours_end") or "08:00"), time(8, 0))
    current_clock = current.time().replace(tzinfo=None)

    if start == end:
        return 0
    if start < end:
        in_quiet_hours = start <= current_clock < end
        target_date = current.date()
    else:
        in_quiet_hours = current_clock >= start or current_clock < end
        target_date = current.date() + timedelta(days=1) if current_clock >= start else current.date()
    if not in_quiet_hours:
        return 0
    target = datetime.combine(target_date, end, tzinfo=timezone)
    return max(1, ceil((target - current).total_seconds() / 60))


def retention_push_allowed(metadata: dict, category: str, *, now: datetime | None = None) -> bool:
    if category not in {"retention", "digest"}:
        return True
    if metadata.get("retention_push_enabled", True) is False:
        return False
    if category == "digest" and metadata.get("weekly_digest_enabled", True) is False:
        return False
    frequency = str(metadata.get("notification_frequency") or "balanced")
    if frequency == "essential":
        return False
    cap = 4 if frequency == "more" else 2
    cutoff = (now or datetime.now(UTC)) - timedelta(days=7)
    recent = 0
    for raw_value in metadata.get("mobile_retention_sent_at", []):
        try:
            value = datetime.fromisoformat(str(raw_value).replace("Z", "+00:00"))
            if value.tzinfo is None:
                value = value.replace(tzinfo=UTC)
            if value >= cutoff:
                recent += 1
        except ValueError:
            continue
    return recent < cap


async def _push_profile(session: AsyncSession, user: User) -> Buyer | Supplier | None:
    role = user.role.value if hasattr(user.role, "value") else str(user.role)
    if role == "supplier":
        return (
            await session.execute(select(Supplier).where(Supplier.user_id == user.id))
        ).scalar_one_or_none()
    supplier = (
        await session.execute(select(Supplier).where(Supplier.user_id == user.id))
    ).scalar_one_or_none()
    if supplier and (supplier.metadata_json or {}).get("expo_push_token"):
        return supplier
    return (
        await session.execute(select(Buyer).where(Buyer.user_id == user.id))
    ).scalar_one_or_none()


class MobilePushService:
    async def send_to_phone(
        self,
        session: AsyncSession,
        message: MobilePushMessage,
    ) -> dict | None:
        user = (
            await session.execute(
                select(User).where(
                    User.phone.in_(phone_lookup_values(message.to_phone, settings.default_country_code))
                )
            )
        ).scalar_one_or_none()
        if not user or not user.is_active:
            return None
        profile = await _push_profile(session, user)
        metadata = dict(profile.metadata_json or {}) if profile else {}
        if not retention_push_allowed(metadata, message.category):
            return None
        notification = await persist_in_app_notification(session, user, message)
        token = metadata.get("expo_push_token")
        if not is_expo_push_token(token):
            return {"status": "in_app_only", "notification_id": notification.id}
        if message.event_key and message.event_key in metadata.get("mobile_push_event_keys", []):
            return None

        quiet_delay = quiet_hours_delay_minutes(metadata)
        urgent_lead_bypass = (
            message.priority == "urgent"
            and isinstance(profile, Supplier)
            and metadata.get("urgent_leads_during_quiet_hours", False) is True
        )
        if quiet_delay and not message.bypass_quiet_hours and not urgent_lead_bypass:
            task_seed = message.event_key or (
                f"{user.id}:{message.title}:{message.data.get('event')}:{datetime.now(UTC).date().isoformat()}"
            )
            task_id = sha1(task_seed.encode("utf-8")).hexdigest()[:32]
            CloudTasksService().schedule_mobile_push_delivery(
                {
                    "to_phone": message.to_phone,
                    "title": message.title,
                    "body": message.body,
                    "data": message.data,
                    "category": message.category,
                    "priority": message.priority,
                    "event_key": message.event_key,
                },
                delay_minutes=quiet_delay,
                task_id=task_id,
            )
            return {"status": "scheduled", "delay_minutes": quiet_delay}

        payload = {
            "to": token,
            "sound": "default",
            "priority": "high" if message.priority == "urgent" else "normal",
            "channelId": "work",
            "title": message.title,
            "body": message.body,
            "data": notification.data_json,
        }
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(EXPO_PUSH_URL, json=payload, headers=_expo_headers())
            response.raise_for_status()
            result = response.json()
        ticket = result.get("data") or {}
        if ticket.get("status") == "error":
            await self._handle_terminal_error(profile, ticket)
            latest_metadata = dict(profile.metadata_json or {}) if profile else metadata
            latest_metadata["mobile_push_last_status"] = "ticket_error"
            latest_metadata["mobile_push_last_error"] = (ticket.get("details") or {}).get("error") or ticket.get("message")
            latest_metadata["mobile_push_last_checked_at"] = datetime.now(UTC).isoformat()
            if profile:
                profile.metadata_json = latest_metadata
            logger.warning("mobile_push_ticket_error", user_id=user.id, ticket=ticket)
            return ticket
        receipt_id = ticket.get("id")
        if receipt_id:
            CloudTasksService().schedule_mobile_push_receipt(
                receipt_id=receipt_id,
                user_id=user.id,
                delay_minutes=15,
            )
        if message.event_key:
            keys = [*metadata.get("mobile_push_event_keys", []), message.event_key][-100:]
            metadata["mobile_push_event_keys"] = keys
        if message.category in {"retention", "digest"}:
            history = [*metadata.get("mobile_retention_sent_at", []), datetime.now(UTC).isoformat()][-20:]
            metadata["mobile_retention_sent_at"] = history
            if message.category == "digest":
                metadata["last_weekly_digest_at"] = datetime.now(UTC).isoformat()
        metadata["mobile_push_last_status"] = "ticket_created"
        metadata["mobile_push_last_error"] = None
        metadata["mobile_push_last_checked_at"] = datetime.now(UTC).isoformat()
        if profile:
            profile.metadata_json = metadata
        logger.info("mobile_push_ticket_created", user_id=user.id, receipt_id=receipt_id)
        return ticket

    async def check_receipt(
        self,
        session: AsyncSession,
        receipt_id: str,
        user_id: str,
    ) -> dict | None:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                EXPO_RECEIPTS_URL,
                json={"ids": [receipt_id]},
                headers=_expo_headers(),
            )
            response.raise_for_status()
            result = response.json()
        receipt = (result.get("data") or {}).get(receipt_id)
        if not receipt:
            return None
        if receipt.get("status") == "error":
            user = await session.get(User, user_id)
            profile = await _push_profile(session, user) if user else None
            await self._handle_terminal_error(profile, receipt)
            logger.warning("mobile_push_receipt_error", user_id=user_id, receipt=receipt)
        user = await session.get(User, user_id)
        profile = await _push_profile(session, user) if user else None
        if profile:
            metadata = dict(profile.metadata_json or {})
            metadata["mobile_push_last_status"] = f"receipt_{receipt.get('status') or 'unknown'}"
            metadata["mobile_push_last_error"] = (receipt.get("details") or {}).get("error") if receipt.get("status") == "error" else None
            metadata["mobile_push_last_checked_at"] = datetime.now(UTC).isoformat()
            profile.metadata_json = metadata
        return receipt

    async def _handle_terminal_error(self, profile: Buyer | Supplier | None, result: dict) -> None:
        if not profile or (result.get("details") or {}).get("error") != "DeviceNotRegistered":
            return
        metadata = dict(profile.metadata_json or {})
        metadata.pop("expo_push_token", None)
        profile.metadata_json = metadata


async def dispatch_mobile_pushes(
    session: AsyncSession,
    messages: list[MobilePushMessage] | None,
) -> int:
    if not messages:
        return 0
    sent = 0
    service = MobilePushService()
    for message in messages:
        try:
            if await service.send_to_phone(session, message):
                sent += 1
        except Exception:
            logger.exception("mobile_push_dispatch_failed", to_phone=message.to_phone)
    await session.commit()
    return sent
