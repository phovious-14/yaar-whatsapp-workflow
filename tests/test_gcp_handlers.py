import base64
import json
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.pubsub_handlers import router as pubsub_router
from app.api.routes.cloud_tasks_handlers import router as tasks_router
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.user import Buyer, Supplier, User
from app.models.message_log import MessageLog, MessageDirection


@pytest.fixture
def test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(pubsub_router, prefix="/pubsub")
    app.include_router(tasks_router, prefix="/tasks")
    return app


@pytest.fixture
def client(test_app) -> TestClient:
    return TestClient(test_app)


# ── Pub/Sub Handlers Tests ──

def test_pubsub_empty_payload(client) -> None:
    # Test sending empty envelope
    res = client.post("/pubsub/inbound-message", json={})
    assert res.status_code == 200
    assert res.json() == {"status": "ignored"}


@patch("app.api.routes.pubsub_handlers._message_already_processed")
@patch("app.api.routes.pubsub_handlers.WorkflowOrchestrator")
@patch("app.api.routes.pubsub_handlers._log_inbound_message")
@patch("app.api.routes.pubsub_handlers._send_workflow_responses")
def test_pubsub_message_processing(
    mock_send, mock_log_inbound, mock_orchestrator, mock_already_processed, client
) -> None:
    mock_already_processed.return_value = False

    # Mock workflow orchestrator result
    mock_wf = MagicMock()
    mock_wf.handled = True
    async_orchestrator = AsyncMock()
    async_orchestrator.handle_inbound_message.return_value = mock_wf
    mock_orchestrator.return_value = async_orchestrator

    # Prepare Pub/Sub payload
    inner_payload = {
        "provider_message_id": "msg-123",
        "from_phone": "919999999999",
        "message_type": "text",
        "body_text": "Need steel bolts",
    }
    encoded_data = base64.b64encode(json.dumps(inner_payload).encode("utf-8")).decode("utf-8")
    envelope = {
        "message": {
            "data": encoded_data,
            "messageId": "pubsub-msg-1",
        }
    }

    # Set up DB session mock
    mock_session = AsyncMock()
    from app.core.database import get_session
    from app.core.gcp_auth import verify_gcp_oidc_token
    client.app.dependency_overrides[get_session] = lambda: mock_session
    client.app.dependency_overrides[verify_gcp_oidc_token] = lambda: {"email": "pubsub@test"}

    res = client.post("/pubsub/inbound-message", json=envelope)

    assert res.status_code == 200
    assert res.json() == {"status": "ok"}
    async_orchestrator.handle_inbound_message.assert_called_once_with(mock_session, inner_payload)
    mock_log_inbound.assert_called_once_with(mock_session, inner_payload)
    mock_send.assert_called_once_with(mock_wf, "919999999999")

    client.app.dependency_overrides.clear()


@patch("app.api.routes.pubsub_handlers._message_already_processed")
def test_pubsub_duplicate_message(mock_already_processed, client) -> None:
    mock_already_processed.return_value = True

    inner_payload = {
        "provider_message_id": "msg-duplicate",
        "from_phone": "919999999999",
    }
    encoded_data = base64.b64encode(json.dumps(inner_payload).encode("utf-8")).decode("utf-8")
    envelope = {"message": {"data": encoded_data}}

    mock_session = AsyncMock()
    from app.core.database import get_session
    from app.core.gcp_auth import verify_gcp_oidc_token
    client.app.dependency_overrides[get_session] = lambda: mock_session
    client.app.dependency_overrides[verify_gcp_oidc_token] = lambda: {"email": "pubsub@test"}

    res = client.post("/pubsub/inbound-message", json=envelope)

    assert res.status_code == 200
    assert res.json() == {"status": "duplicate"}

    client.app.dependency_overrides.clear()


@patch("app.api.routes.pubsub_handlers.settings.app_env", "production")
@patch("app.api.routes.pubsub_handlers.settings.staging_test_numbers", "919974628189")
@patch("app.api.routes.pubsub_handlers.WorkflowOrchestrator")
def test_production_pubsub_skips_staging_phone(mock_orchestrator, client) -> None:
    inner_payload = {
        "provider_message_id": "staging-msg-1",
        "from_phone": "919974628189",
        "message_type": "text",
        "body_text": "hi",
    }
    encoded_data = base64.b64encode(json.dumps(inner_payload).encode("utf-8")).decode("utf-8")
    envelope = {"message": {"data": encoded_data}}

    mock_session = AsyncMock()
    from app.core.database import get_session
    from app.core.gcp_auth import verify_gcp_oidc_token
    client.app.dependency_overrides[get_session] = lambda: mock_session
    client.app.dependency_overrides[verify_gcp_oidc_token] = lambda: {"email": "pubsub@test"}

    res = client.post("/pubsub/inbound-message", json=envelope)

    assert res.status_code == 200
    assert res.json() == {"status": "staging_routed_elsewhere"}
    mock_orchestrator.assert_not_called()
    mock_session.commit.assert_not_called()

    client.app.dependency_overrides.clear()


# ── Cloud Tasks Handlers Tests ──

def test_tasks_supplier_followup_missing_params(client) -> None:
    res = client.post("/tasks/supplier-followup", json={})
    assert res.status_code == 200
    assert res.json() == {"status": "invalid_payload"}


@patch("app.api.routes.cloud_tasks_handlers.WhatsAppClient")
def test_tasks_supplier_followup_success(mock_wa_client, client) -> None:
    # Setup mock client
    mock_wa = AsyncMock()
    mock_wa_client.return_value = mock_wa

    mock_session = AsyncMock()

    # Mocks for query results
    mock_inquiry = Inquiry(
        id="inq-1",
        status=InquiryStatus.waiting_for_quotes,
        structured_json={"product": "SS Bolts 10mm"},
    )
    mock_route = InquirySupplierRoute(
        inquiry_id="inq-1",
        supplier_id="sup-1",
        status=InquirySupplierRouteStatus.sent,
        retry_count=0,
    )
    mock_supplier = Supplier(id="sup-1", user_id="user-s1")
    mock_user = User(id="user-s1", phone="919888888888")

    # Sequence of DB executions:
    # 1. Inquiry lookup
    # 2. Supplier route lookup
    # 3. Supplier lookup
    # 4. Supplier User lookup
    # Prepare execute responses
    m_inq_res = MagicMock()
    m_inq_res.scalar_one_or_none.return_value = mock_inquiry

    m_route_res = MagicMock()
    m_route_res.scalar_one_or_none.return_value = mock_route

    m_sup_res = MagicMock()
    m_sup_res.scalar_one_or_none.return_value = mock_supplier

    m_user_res = MagicMock()
    m_user_res.scalar_one_or_none.return_value = mock_user

    mock_session.execute.side_effect = [m_inq_res, m_route_res, m_sup_res, m_user_res]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    payload = {"inquiry_id": "inq-1", "supplier_id": "sup-1"}
    res = client.post("/tasks/supplier-followup", json=payload)

    assert res.status_code == 200
    assert res.json() == {"status": "ok"}
    assert mock_route.retry_count == 1
    mock_wa.send_text.assert_called_once_with(
        "919888888888",
        "🔔 Reminder: You have a pending inquiry for *SS Bolts 10mm*.\n\n"
        "Please reply with your quote (price, delivery time) or type *decline* to skip.",
    )

    client.app.dependency_overrides.clear()


@patch("app.api.routes.cloud_tasks_handlers.WhatsAppClient")
def test_tasks_supplier_followup_marks_unresponded_on_third_try(mock_wa_client, client) -> None:
    mock_wa = AsyncMock()
    mock_wa_client.return_value = mock_wa

    mock_session = AsyncMock()

    mock_inquiry = Inquiry(
        id="inq-1",
        status=InquiryStatus.waiting_for_quotes,
        structured_json={"product": "SS Bolts 10mm"},
    )
    mock_route = InquirySupplierRoute(
        inquiry_id="inq-1",
        supplier_id="sup-1",
        status=InquirySupplierRouteStatus.sent,
        retry_count=2,
    )
    mock_supplier = Supplier(id="sup-1", user_id="user-s1")
    mock_user = User(id="user-s1", phone="919888888888")

    m_inq_res = MagicMock()
    m_inq_res.scalar_one_or_none.return_value = mock_inquiry
    m_route_res = MagicMock()
    m_route_res.scalar_one_or_none.return_value = mock_route
    m_sup_res = MagicMock()
    m_sup_res.scalar_one_or_none.return_value = mock_supplier
    m_user_res = MagicMock()
    m_user_res.scalar_one_or_none.return_value = mock_user

    mock_session.execute.side_effect = [m_inq_res, m_route_res, m_sup_res, m_user_res]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    payload = {"inquiry_id": "inq-1", "supplier_id": "sup-1"}
    res = client.post("/tasks/supplier-followup", json=payload)

    assert res.status_code == 200
    assert res.json() == {"status": "ok"}
    assert mock_route.status == InquirySupplierRouteStatus.no_response
    assert mock_route.metadata_json.get("unresponded") is True
    mock_wa.send_text.assert_not_called()

    client.app.dependency_overrides.clear()


@patch("app.api.routes.cloud_tasks_handlers.WhatsAppClient")
def test_tasks_inquiry_expiry_success(mock_wa_client, client) -> None:
    mock_wa = AsyncMock()
    mock_wa_client.return_value = mock_wa

    mock_session = AsyncMock()

    mock_inquiry = Inquiry(
        id="inq-1",
        buyer_id="buyer-1",
        status=InquiryStatus.waiting_for_quotes,
        structured_json={"product": "SS Bolts 10mm"},
    )
    mock_route_1 = InquirySupplierRoute(
        inquiry_id="inq-1",
        supplier_id="sup-1",
        status=InquirySupplierRouteStatus.sent,
    )
    mock_buyer = Buyer(id="buyer-1", user_id="user-b1")
    mock_user = User(id="user-b1", phone="919777777777")

    # Sequence of DB executions:
    # 1. Inquiry lookup
    # 2. Open routes lookup (scalars.all)
    # 3. Buyer lookup
    # 4. Buyer User lookup
    m_inq_res = MagicMock()
    m_inq_res.scalar_one_or_none.return_value = mock_inquiry

    m_routes_res = MagicMock()
    m_routes_res.scalars.return_value.all.return_value = [mock_route_1]

    m_buyer_res = MagicMock()
    m_buyer_res.scalar_one_or_none.return_value = mock_buyer

    m_user_res = MagicMock()
    m_user_res.scalar_one_or_none.return_value = mock_user

    mock_session.execute.side_effect = [m_inq_res, m_routes_res, m_buyer_res, m_user_res]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post("/tasks/inquiry-expiry", json={"inquiry_id": "inq-1"})

    assert res.status_code == 200
    assert res.json() == {"status": "ok"}
    assert mock_inquiry.status == InquiryStatus.expired
    assert mock_route_1.status == InquirySupplierRouteStatus.no_response
    mock_wa.send_text.assert_called_once_with(
        "919777777777",
        "⏰ Your inquiry for *SS Bolts 10mm* has expired without enough supplier quotes. "
        "You can submit a new inquiry anytime by sending your requirement.",
    )

    client.app.dependency_overrides.clear()
