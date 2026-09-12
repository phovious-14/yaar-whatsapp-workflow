import base64
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.cloud_tasks_handlers import router as tasks_router
from app.api.routes.pubsub_handlers import router as pubsub_router
from app.core.database import get_session
from app.core.gcp_auth import verify_gcp_oidc_token
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.user import Buyer, Supplier, User


@pytest.fixture
def test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(pubsub_router, prefix="/pubsub")
    app.include_router(tasks_router, prefix="/tasks")
    app.dependency_overrides[verify_gcp_oidc_token] = lambda: {"email": "tasks@test"}
    return app


@pytest.fixture
def client(test_app) -> TestClient:
    return TestClient(test_app)


def _envelope(payload: dict) -> dict:
    data = base64.b64encode(json.dumps(payload).encode()).decode()
    return {"message": {"data": data, "messageId": "pubsub-msg-1"}}


def _scalar_result(value):
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    return result


def test_pubsub_empty_payload(client) -> None:
    response = client.post("/pubsub/inbound-message", json={})
    assert response.status_code == 200
    assert response.json() == {"status": "ignored"}


def test_pubsub_invalid_message_data_returns_400(client) -> None:
    response = client.post(
        "/pubsub/inbound-message",
        json={"message": {"data": "not-valid-base64"}},
    )
    assert response.status_code == 400


def test_pubsub_message_processing(client) -> None:
    message = {
        "provider_message_id": "msg-123",
        "from_phone": "919999999999",
        "message_type": "text",
        "body_text": "Need steel bolts",
    }
    session = AsyncMock()
    workflow = MagicMock(handled=True, mobile_push_messages=None)
    orchestrator = AsyncMock()
    orchestrator.handle_inbound_message.return_value = workflow
    client.app.dependency_overrides[get_session] = lambda: session

    with (
        patch(
            "app.api.routes.pubsub_handlers._message_already_processed",
            new=AsyncMock(return_value=False),
        ),
        patch("app.api.routes.pubsub_handlers.WorkflowOrchestrator", return_value=orchestrator),
        patch(
            "app.api.routes.pubsub_handlers._log_inbound_message",
            new=AsyncMock(),
        ) as log_inbound,
        patch("app.api.routes.pubsub_handlers.queue_workflow_responses") as queue,
        patch(
            "app.api.routes.pubsub_handlers.deliver_pending_outbox",
            new=AsyncMock(),
        ) as deliver,
    ):
        response = client.post("/pubsub/inbound-message", json=_envelope(message))

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    orchestrator.handle_inbound_message.assert_awaited_once_with(session, message)
    log_inbound.assert_awaited_once_with(session, message)
    queue.assert_called_once_with(session, workflow, "919999999999", "msg-123")
    session.commit.assert_awaited_once()
    deliver.assert_awaited_once_with(session, "msg-123")


def test_pubsub_mobile_push_is_not_blocked_by_whatsapp_delivery_failure(client) -> None:
    message = {
        "provider_message_id": "msg-closed-window",
        "from_phone": "919999999999",
        "message_type": "text",
        "body_text": "Need steel bolts",
    }
    session = AsyncMock()
    push_messages = [MagicMock()]
    workflow = MagicMock(handled=True, mobile_push_messages=push_messages)
    orchestrator = AsyncMock()
    orchestrator.handle_inbound_message.return_value = workflow
    client.app.dependency_overrides[get_session] = lambda: session
    delivery_order: list[str] = []

    async def dispatch_pushes(*_args):
        delivery_order.append("mobile")
        return 1

    async def fail_whatsapp(*_args):
        delivery_order.append("whatsapp")
        raise RuntimeError("WhatsApp template unavailable")

    with (
        patch(
            "app.api.routes.pubsub_handlers._message_already_processed",
            new=AsyncMock(return_value=False),
        ),
        patch("app.api.routes.pubsub_handlers.WorkflowOrchestrator", return_value=orchestrator),
        patch("app.api.routes.pubsub_handlers._log_inbound_message", new=AsyncMock()),
        patch("app.api.routes.pubsub_handlers.queue_workflow_responses"),
        patch("app.api.routes.pubsub_handlers.dispatch_mobile_pushes", side_effect=dispatch_pushes) as dispatch,
        patch("app.api.routes.pubsub_handlers.deliver_pending_outbox", side_effect=fail_whatsapp),
        pytest.raises(RuntimeError, match="WhatsApp template unavailable"),
    ):
        client.post("/pubsub/inbound-message", json=_envelope(message))

    dispatch.assert_awaited_once_with(session, push_messages)
    assert delivery_order == ["mobile", "whatsapp"]


def test_pubsub_duplicate_message_drains_outbox(client) -> None:
    message = {
        "provider_message_id": "msg-duplicate",
        "from_phone": "919999999999",
    }
    session = AsyncMock()
    client.app.dependency_overrides[get_session] = lambda: session

    with (
        patch(
            "app.api.routes.pubsub_handlers._message_already_processed",
            new=AsyncMock(return_value=True),
        ),
        patch(
            "app.api.routes.pubsub_handlers.deliver_pending_outbox",
            new=AsyncMock(),
        ) as deliver,
        patch("app.api.routes.pubsub_handlers.CloudTasksService") as tasks,
    ):
        response = client.post("/pubsub/inbound-message", json=_envelope(message))

    assert response.status_code == 200
    assert response.json() == {"status": "duplicate"}
    deliver.assert_awaited_once_with(session, "msg-duplicate")
    tasks.return_value.schedule_whatsapp_window_reminder.assert_called_once_with(
        "919999999999",
        "msg-duplicate",
    )


def test_pubsub_reminder_schedule_failure_is_retryable(client) -> None:
    message = {
        "provider_message_id": "msg-reminder-failure",
        "from_phone": "919999999999",
        "message_type": "text",
        "body_text": "hi",
    }
    session = AsyncMock()
    workflow = MagicMock(handled=False, mobile_push_messages=None)
    orchestrator = AsyncMock()
    orchestrator.handle_inbound_message.return_value = workflow
    client.app.dependency_overrides[get_session] = lambda: session

    with (
        patch("app.api.routes.pubsub_handlers._message_already_processed", new=AsyncMock(return_value=False)),
        patch("app.api.routes.pubsub_handlers.WorkflowOrchestrator", return_value=orchestrator),
        patch("app.api.routes.pubsub_handlers._log_inbound_message", new=AsyncMock()),
        patch("app.api.routes.pubsub_handlers.CloudTasksService") as tasks,
    ):
        tasks.return_value.schedule_whatsapp_window_reminder.side_effect = RuntimeError("queue unavailable")
        response = client.post("/pubsub/inbound-message", json=_envelope(message))

    assert response.status_code == 503
    assert response.json()["detail"] == "WhatsApp reminder scheduling failed"


@patch("app.api.routes.pubsub_handlers.settings.app_env", "production")
def test_production_pubsub_skips_staging_phone(client) -> None:
    message = {
        "provider_message_id": "staging-msg-1",
        "from_phone": "919974628189",
        "message_type": "text",
        "body_text": "hi",
    }
    session = AsyncMock()
    client.app.dependency_overrides[get_session] = lambda: session

    with (
        patch("app.api.routes.pubsub_handlers.WorkflowOrchestrator") as orchestrator,
            patch(
                "app.api.routes.pubsub_handlers.whatsapp_routing_registry.decision_for_phone",
                AsyncMock(return_value="staging"),
            ),
    ):
        response = client.post("/pubsub/inbound-message", json=_envelope(message))

    assert response.status_code == 200
    assert response.json() == {"status": "staging_routed_elsewhere"}
    orchestrator.assert_not_called()
    session.commit.assert_not_called()


@patch("app.api.routes.pubsub_handlers.settings.app_env", "production")
def test_production_pubsub_rejects_stamped_staging_event(client) -> None:
    message = {
        "provider_message_id": "staging-msg-stamped",
        "from_phone": "919974628189",
        "message_type": "text",
        "body_text": "hi",
        "routing_environment": "staging",
    }
    session = AsyncMock()
    client.app.dependency_overrides[get_session] = lambda: session

    with patch("app.api.routes.pubsub_handlers.WorkflowOrchestrator") as orchestrator:
        response = client.post("/pubsub/inbound-message", json=_envelope(message))

    assert response.status_code == 200
    assert response.json() == {"status": "wrong_environment"}
    orchestrator.assert_not_called()
    session.commit.assert_not_called()


def test_tasks_supplier_followup_missing_params(client) -> None:
    response = client.post("/tasks/supplier-followup", json={})
    assert response.status_code == 400


def test_whatsapp_window_reminder_reschedules_latest_activity(client) -> None:
    session = AsyncMock()
    latest = MagicMock(
        provider_message_id="latest-message",
        created_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    session.execute.return_value = _scalar_result(latest)
    client.app.dependency_overrides[get_session] = lambda: session

    with patch("app.api.routes.cloud_tasks_handlers.CloudTasksService") as tasks:
        response = client.post(
            "/tasks/whatsapp-window-reminder",
            json={"phone": "919999999999", "provider_message_id": "older-message"},
        )

    assert response.status_code == 200
    assert response.json() == {"status": "rescheduled_latest"}
    tasks.return_value.schedule_whatsapp_window_reminder.assert_called_once_with(
        "919999999999",
        "latest-message",
    )


@patch("app.api.routes.cloud_tasks_handlers.settings.app_primary_channel", True)
def test_whatsapp_window_reminder_is_disabled_for_app_primary(client) -> None:
    response = client.post(
        "/tasks/whatsapp-window-reminder",
        json={"phone": "919999999999", "provider_message_id": "message-1"},
    )

    assert response.status_code == 200
    assert response.json() == {"status": "skipped_app_primary"}


def test_late_whatsapp_window_reminder_sends_reactivation_template(client) -> None:
    session = AsyncMock()
    latest = MagicMock(
        provider_message_id="latest-message",
        created_at=datetime.now(UTC) - timedelta(hours=24, minutes=5),
    )
    user = User(id="user-1", phone="919999999999", is_active=True)
    supplier = Supplier(
        id="supplier-1",
        user_id="user-1",
        is_active=True,
        metadata_json={"verification_status": "approved", "accepting_leads": True},
    )
    latest_result = _scalar_result(latest)
    supplier_result = MagicMock()
    supplier_result.first.return_value = (user, supplier)
    session.execute.side_effect = [latest_result, supplier_result]
    client.app.dependency_overrides[get_session] = lambda: session

    with (
        patch("app.api.routes.cloud_tasks_handlers.deliver_pending_outbox", new=AsyncMock(return_value=0)) as deliver,
        patch("app.api.routes.cloud_tasks_handlers.queue_outbox_message") as queue,
    ):
        response = client.post(
            "/tasks/whatsapp-window-reminder",
            json={"phone": "919999999999", "provider_message_id": "latest-message"},
        )

    assert response.status_code == 200
    assert response.json() == {"status": "reactivation_sent"}
    assert "WhatsApp replies are paused" in queue.call_args.kwargs["body"]
    assert deliver.await_count == 2


def test_tasks_supplier_followup_success(client) -> None:
    session = AsyncMock()
    inquiry = Inquiry(
        id="inq-1",
        status=InquiryStatus.waiting_for_quotes,
        structured_json={"product": "SS Bolts 10mm"},
    )
    route = InquirySupplierRoute(
        inquiry_id="inq-1",
        supplier_id="sup-1",
        status=InquirySupplierRouteStatus.sent,
        retry_count=0,
    )
    supplier = Supplier(
        id="sup-1",
        user_id="user-s1",
        is_active=True,
        metadata_json={"verification_status": "approved"},
    )
    user = User(id="user-s1", phone="919888888888", is_active=True)
    session.execute.side_effect = [
        _scalar_result(inquiry),
        _scalar_result(route),
        _scalar_result(supplier),
        _scalar_result(user),
    ]
    client.app.dependency_overrides[get_session] = lambda: session

    with (
        patch(
            "app.api.routes.cloud_tasks_handlers.deliver_pending_outbox",
            new=AsyncMock(return_value=0),
        ) as deliver,
        patch("app.api.routes.cloud_tasks_handlers.queue_outbox_message") as queue,
        patch("app.api.routes.cloud_tasks_handlers.CloudTasksService") as tasks,
    ):
        response = client.post(
            "/tasks/supplier-followup",
            json={"inquiry_id": "inq-1", "supplier_id": "sup-1"},
        )

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert route.retry_count == 1
    assert queue.call_count == 1
    queue.assert_any_call(
        session,
        source_message_id="task:supplier-followup:inq-1:sup-1:initial:0",
        index=0,
        to_phone="919888888888",
        kind="text",
        body=(
            "🔔 *Quote still needed · SS Bolts 10mm*\n\n"
            "Open the request to send your price and delivery time, or reply *decline* to pass."
        ),
    )
    tasks.return_value.schedule_supplier_followup.assert_called_once_with(
        inquiry_id="inq-1",
        supplier_id="sup-1",
        delay_minutes=30,
        retry_number=1,
        generation="initial",
    )


def test_tasks_supplier_followup_skips_inactive_supplier(client) -> None:
    session = AsyncMock()
    inquiry = Inquiry(id="inq-1", status=InquiryStatus.waiting_for_quotes)
    route = InquirySupplierRoute(
        inquiry_id="inq-1",
        supplier_id="sup-1",
        status=InquirySupplierRouteStatus.sent,
        retry_count=0,
    )
    supplier = Supplier(
        id="sup-1",
        user_id="user-s1",
        is_active=False,
        metadata_json={"verification_status": "approved"},
    )
    user = User(id="user-s1", phone="919888888888", is_active=False)
    session.execute.side_effect = [
        _scalar_result(inquiry),
        _scalar_result(route),
        _scalar_result(supplier),
        _scalar_result(user),
    ]
    client.app.dependency_overrides[get_session] = lambda: session

    with (
        patch(
            "app.api.routes.cloud_tasks_handlers.deliver_pending_outbox",
            new=AsyncMock(return_value=0),
        ) as deliver,
        patch("app.api.routes.cloud_tasks_handlers.queue_outbox_message") as queue,
        patch("app.api.routes.cloud_tasks_handlers.CloudTasksService") as tasks,
    ):
        response = client.post(
            "/tasks/supplier-followup",
            json={"inquiry_id": "inq-1", "supplier_id": "sup-1"},
        )

    assert response.status_code == 200
    assert response.json() == {"status": "skipped_inactive_supplier"}
    queue.assert_not_called()
    tasks.return_value.schedule_supplier_followup.assert_not_called()
    assert deliver.await_count == 1


def test_tasks_supplier_followup_marks_unresponded(client) -> None:
    session = AsyncMock()
    inquiry = Inquiry(id="inq-1", status=InquiryStatus.waiting_for_quotes)
    route = InquirySupplierRoute(
        inquiry_id="inq-1",
        supplier_id="sup-1",
        status=InquirySupplierRouteStatus.sent,
        retry_count=2,
    )
    session.execute.side_effect = [_scalar_result(inquiry), _scalar_result(route)]
    client.app.dependency_overrides[get_session] = lambda: session

    with (
        patch(
            "app.api.routes.cloud_tasks_handlers.deliver_pending_outbox",
            new=AsyncMock(return_value=0),
        ),
        patch("app.api.routes.cloud_tasks_handlers.queue_outbox_message") as queue,
        patch(
            "app.api.routes.cloud_tasks_handlers.dispatch_mobile_pushes",
            new=AsyncMock(return_value=2),
        ),
    ):
        response = client.post(
            "/tasks/supplier-followup",
            json={
                "inquiry_id": "inq-1",
                "supplier_id": "sup-1",
                "retry_number": 2,
            },
        )

    assert response.status_code == 200
    assert response.json() == {"status": "marked_unresponded"}
    assert route.status == InquirySupplierRouteStatus.no_response
    assert route.metadata_json["unresponded"] is True
    queue.assert_not_called()


def test_tasks_inquiry_expiry_success(client) -> None:
    session = AsyncMock()
    inquiry = Inquiry(
        id="inq-1",
        buyer_id="buyer-1",
        status=InquiryStatus.waiting_for_quotes,
        structured_json={"product": "SS Bolts 10mm"},
    )
    route = InquirySupplierRoute(
        inquiry_id="inq-1",
        supplier_id="sup-1",
        status=InquirySupplierRouteStatus.sent,
    )
    buyer = Buyer(id="buyer-1", user_id="user-b1")
    user = User(id="user-b1", phone="919777777777")
    routes_result = MagicMock()
    routes_result.all.return_value = [(route, Supplier(id="sup-1", user_id="user-s1"), User(id="user-s1", phone="919888888888"))]
    quote_count_result = MagicMock()
    quote_count_result.scalar_one.return_value = 0
    session.execute.side_effect = [
        _scalar_result(inquiry),
        routes_result,
        _scalar_result(buyer),
        _scalar_result(user),
        quote_count_result,
    ]
    client.app.dependency_overrides[get_session] = lambda: session

    with (
        patch(
            "app.api.routes.cloud_tasks_handlers.deliver_pending_outbox",
            new=AsyncMock(return_value=0),
        ),
        patch("app.api.routes.cloud_tasks_handlers.queue_outbox_message") as queue,
        patch(
            "app.api.routes.cloud_tasks_handlers.dispatch_mobile_pushes",
            new=AsyncMock(return_value=2),
        ),
    ):
        response = client.post("/tasks/inquiry-expiry", json={"inquiry_id": "inq-1"})

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert inquiry.status == InquiryStatus.expired
    assert route.status == InquirySupplierRouteStatus.expired
    assert queue.call_count == 2
    queue.assert_any_call(
        session,
        source_message_id="task:inquiry-expiry:inq-1",
        index=0,
        to_phone="919777777777",
        kind="text",
        body=(
            "⏳ *Request closed · inq-1*\n\n"
            "No usable supplier quote arrived for SS Bolts 10mm. You can submit the request again anytime."
        ),
    )
    queue.assert_any_call(
        session,
        source_message_id="task:inquiry-expiry:inq-1",
        index=1,
        to_phone="919888888888",
        kind="text",
        body="⏳ *Quote window closed · inq-1*\n\nNo further quote is needed.",
    )


def test_task_delivery_failure_returns_500(client) -> None:
    session = AsyncMock()
    client.app.dependency_overrides[get_session] = lambda: session
    with patch(
        "app.api.routes.cloud_tasks_handlers.deliver_pending_outbox",
        new=AsyncMock(side_effect=RuntimeError("Meta unavailable")),
    ):
        response = client.post(
            "/tasks/supplier-followup",
            json={"inquiry_id": "inq-1", "supplier_id": "sup-1"},
        )
    assert response.status_code == 500
    session.rollback.assert_awaited_once()
