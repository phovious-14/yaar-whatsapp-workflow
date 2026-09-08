import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.models.conversation import Conversation
from app.models.inquiry import Inquiry
from app.models.quote import Quote
from app.models.user import Buyer, User, UserRole
from app.core.config import settings
from app.services.channel_policy import app_cta, app_home_path, mobile_app_url
from app.services.mobile_push import (
    MobilePushService,
    _expo_headers,
    is_expo_push_token,
    notification_path,
    quiet_hours_delay_minutes,
    retention_push_allowed,
)
from app.services.workflow_orchestrator import WorkflowOrchestrator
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


def test_mobile_notification_paths_are_persona_aware() -> None:
    assert notification_path({"persona": "supplier", "route_id": "route-1"}) == "/supplier/lead/route-1"
    assert notification_path({"persona": "supplier", "inquiry_id": "inquiry-1"}) == "/supplier"
    assert notification_path({"persona": "buyer", "inquiry_id": "inquiry-1"}) == "/buyer/request/inquiry-1"
    assert notification_path({"path": "/support"}) == "/support"


def test_app_cta_uses_canonical_mobile_url(monkeypatch) -> None:
    monkeypatch.setattr(settings, "mobile_app_base_url", "https://www.yaar.buzz/")

    interaction = app_cta("Open the request.", "/supplier/lead/route-1", "Review Request")

    assert mobile_app_url("/buyer") == "https://www.yaar.buzz/buyer"
    assert interaction.cta_url == "https://www.yaar.buzz/supplier/lead/route-1"
    assert interaction.cta_label == "Review Request"
    assert app_home_path(UserRole.supplier) == "/supplier"
    assert app_home_path(UserRole.buyer) == "/buyer"


def test_app_primary_whatsapp_redirects_before_transactional_work(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_primary_channel", True)
    service = WorkflowOrchestrator()
    service._get_or_create_user = AsyncMock(
        return_value=User(
            phone="919999999999",
            role=UserRole.buyer,
            privacy_consent_at=datetime.now(UTC),
            is_active=True,
        )
    )
    service._get_or_create_conversation = AsyncMock(
        return_value=Conversation(user_id="user-1", current_state="registered", metadata_json={})
    )
    service._process_image_ocr = AsyncMock()

    result = asyncio.run(
        service.handle_inbound_message(
            AsyncMock(),
            {
                "from_phone": "919999999999",
                "message_type": "image",
                "media": {"type": "image", "id": "media-1"},
            },
        )
    )

    assert result.response_interaction.cta_url == "https://www.yaar.buzz/buyer"
    service._process_image_ocr.assert_not_awaited()


def test_app_primary_quote_alert_hides_quote_and_contact_details(monkeypatch) -> None:
    monkeypatch.setattr(settings, "app_primary_channel", True)
    inquiry = Inquiry(id="inquiry-1", metadata_json={"short_code": "YQ-ABC123"})
    quote = Quote(id="quote-1", inquiry_id="inquiry-1", supplier_id="supplier-1", price=125)

    message = WorkflowOrchestrator()._buyer_new_quote_message(inquiry, quote, "919999999999")

    assert message.interaction.cta_url == "https://www.yaar.buzz/buyer/request/inquiry-1"
    assert "125" not in message.body
    assert "contact" not in message.body.lower()


def test_app_primary_skips_whatsapp_window_scheduler(monkeypatch) -> None:
    from app.api.routes import pubsub_handlers

    monkeypatch.setattr(settings, "app_primary_channel", True)
    with patch("app.api.routes.pubsub_handlers.CloudTasksService") as tasks:
        pubsub_handlers._schedule_whatsapp_window_reminder(
            {"from_phone": "919999999999", "provider_message_id": "message-1"}
        )

    tasks.assert_not_called()
