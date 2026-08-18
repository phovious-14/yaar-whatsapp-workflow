import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from app.models.user import Buyer
from app.core.config import settings
from app.services.mobile_push import (
    MobilePushService,
    _expo_headers,
    is_expo_push_token,
    quiet_hours_delay_minutes,
    retention_push_allowed,
)
from app.services.whatsapp_window import customer_service_window_open, send_window_safe


def test_customer_service_window_uses_latest_inbound_activity() -> None:
    now = datetime(2026, 8, 8, 12, tzinfo=UTC)

    assert customer_service_window_open(now - timedelta(hours=23, minutes=59), now=now)
    assert not customer_service_window_open(now - timedelta(hours=24), now=now)
    assert not customer_service_window_open(None, now=now)


def test_closed_window_uses_approved_template(monkeypatch) -> None:
    from app.services import whatsapp_window

    inbound = SimpleNamespace(created_at=datetime.now(UTC) - timedelta(hours=25))
    monkeypatch.setattr(whatsapp_window, "latest_inbound_message", AsyncMock(return_value=inbound))
    client = SimpleNamespace(send_template=AsyncMock(return_value={"messages": [{"id": "wamid.1"}]}))
    free_form = AsyncMock(return_value={"messages": [{"id": "wrong"}]})

    response, used_template = asyncio.run(
        send_window_safe(AsyncMock(), client, "919999999999", "A supplier sent a quote.", free_form)
    )

    assert response["messages"][0]["id"] == "wamid.1"
    assert used_template is True
    free_form.assert_not_awaited()
    client.send_template.assert_awaited_once()


def test_device_not_registered_removes_stale_expo_token() -> None:
    profile = Buyer(user_id="user-1", metadata_json={"expo_push_token": "ExponentPushToken[test]", "keep": True})

    asyncio.run(
        MobilePushService()._handle_terminal_error(
            profile,
            {"status": "error", "details": {"error": "DeviceNotRegistered"}},
        )
    )

    assert profile.metadata_json == {"keep": True}


def test_expo_push_token_validation_and_secure_headers(monkeypatch) -> None:
    assert is_expo_push_token("ExpoPushToken[valid-device-token]")
    assert is_expo_push_token("ExponentPushToken[legacy-device-token]")
    assert not is_expo_push_token("not-an-expo-token")

    monkeypatch.setattr(settings, "expo_access_token", "expo-access")
    assert _expo_headers()["Authorization"] == "Bearer expo-access"


def test_mobile_quiet_hours_defer_until_local_morning() -> None:
    metadata = {
        "quiet_hours_enabled": True,
        "quiet_hours_start": "21:00",
        "quiet_hours_end": "08:00",
        "notification_timezone": "Asia/Kolkata",
    }
    now = datetime(2026, 8, 8, 17, 30, tzinfo=UTC)  # 23:00 in India

    assert quiet_hours_delay_minutes(metadata, now=now) == 540


def test_mobile_retention_respects_frequency_and_weekly_cap() -> None:
    now = datetime(2026, 8, 8, 12, tzinfo=UTC)
    balanced = {
        "notification_frequency": "balanced",
        "mobile_retention_sent_at": [
            (now - timedelta(days=1)).isoformat(),
            (now - timedelta(days=2)).isoformat(),
        ],
    }

    assert not retention_push_allowed({"notification_frequency": "essential"}, "digest", now=now)
    assert not retention_push_allowed(balanced, "retention", now=now)
    assert retention_push_allowed(balanced, "operational", now=now)
