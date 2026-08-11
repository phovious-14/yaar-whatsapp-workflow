import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.main import create_app
from app.api.routes.admin import router as admin_router
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.user import User, Buyer, Supplier, UserRole
from app.models.quote import Quote
from app.models.message_log import MessageLog, MessageDirection
from app.models.supplier_delivery import InquirySupplierRoute

# Create a small standalone test app to keep admin tests isolated and fast
@pytest.fixture
def test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(admin_router)
    return app


@pytest.fixture
def client(test_app) -> TestClient:
    class CsrfTestClient(TestClient):
        def request(self, method, url, **kwargs):
            if method.upper() not in {"GET", "HEAD", "OPTIONS"}:
                csrf = self.cookies.get("admin_csrf")
                if csrf:
                    headers = dict(kwargs.pop("headers", {}) or {})
                    headers.setdefault("X-CSRF-Token", csrf)
                    kwargs["headers"] = headers
            return super().request(method, url, **kwargs)

    return CsrfTestClient(test_app)

@pytest.fixture(autouse=True)
def mock_outbound_queue():
    with patch("app.api.routes.admin.outbound_queue") as mock_queue:
        yield mock_queue

def test_admin_auth_protects_routes(client) -> None:
    # Any route other than login/logout/check-auth should return 401 when not logged in
    res = client.get("/admin/api/dashboard")
    assert res.status_code == 401

    res = client.get("/admin/api/inquiries")
    assert res.status_code == 401

def test_admin_login_success(client) -> None:
    # Test checking auth before logging in
    res = client.get("/admin/api/check-auth")
    assert res.json() == {"authenticated": False}

    # Log in
    res = client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )
    assert res.status_code == 200
    assert res.json() == {"status": "success"}

    # Checking auth after logging in should return True
    res = client.get("/admin/api/check-auth")
    assert res.json() == {"authenticated": True}

def test_admin_login_failure(client) -> None:
    res = client.post(
        "/admin/api/login",
        json={"username": "wrong_user", "password": "wrong_password"}
    )
    assert res.status_code == 401
    assert "Invalid credentials" in res.json()["detail"]

def test_admin_logout(client) -> None:
    # Log in first
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )
    
    # Log out
    res = client.post("/admin/api/logout")
    assert res.status_code == 200
    assert res.json() == {"status": "success"}

    # Should be unauthenticated now
    res = client.get("/admin/api/check-auth")
    assert res.json() == {"authenticated": False}

@pytest.mark.asyncio
async def test_get_dashboard_metrics(client) -> None:
    # Log in client session
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    # Mock DB queries
    mock_session = AsyncMock()
    
    mock_res_total = MagicMock()
    mock_res_total.scalar.return_value = 10
    
    mock_res_open = MagicMock()
    mock_res_open.scalar.return_value = 5
    
    mock_res_quotes = MagicMock()
    mock_res_quotes.scalar.return_value = 3
    
    mock_res_suppliers = MagicMock()
    mock_res_suppliers.scalar.return_value = 4
    
    mock_res_today = MagicMock()
    mock_res_today.scalar.return_value = 2
    
    # Mock routes response times
    mock_res_routes = MagicMock()
    mock_res_routes.all.return_value = []
    
    mock_res_waiting = MagicMock()
    mock_res_waiting.scalar.return_value = 3
    
    mock_res_review = MagicMock()
    mock_res_review.scalar.return_value = 1

    # Return mocks in sequence for each execute
    mock_session.execute.side_effect = [
        mock_res_total,
        mock_res_open,
        mock_res_quotes,
        mock_res_suppliers,
        mock_res_today,
        mock_res_routes,
        mock_res_waiting,
        mock_res_review,
        # New metrics: pending_supplier_registrations and total_buyers
            MagicMock(**{"scalar.return_value": 0}),
            MagicMock(**{"scalar.return_value": 3}),
            MagicMock(**{"scalar.return_value": 8}),
            MagicMock(**{"scalar.return_value": 6}),
            MagicMock(**{"scalar.return_value": 2}),
            MagicMock(**{"scalar.return_value": 9}),
    ]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.get("/admin/api/dashboard")
    assert res.status_code == 200
    data = res.json()
    assert data["total_inquiries"] == 10
    assert data["open_inquiries"] == 5
    assert data["quotes_received_today"] == 3
    assert data["suppliers_onboarded"] == 4
    assert data["inquiries_needing_human_review"] == 1
    
    # Clean dependency overrides
    client.app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_get_inquiries_list(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()
    
    # Prepare mock query result rows: (Inquiry, Buyer, User, Quotes Count)
    m_user = User(id="user-1", phone="919000000001", name="Ankit Patel")
    m_buyer = Buyer(id="buyer-1", user_id="user-1", business_name="Patel Engineering")
    m_inquiry = Inquiry(
        id="inq-123",
        buyer_id="buyer-1",
        raw_message="Need SS bolts",
        status=InquiryStatus.draft_inquiry,
        structured_json={"product_name": "bolts", "quantity": 500},
        location="Odhav",
        urgency="today",
        metadata_json={"short_code": "YQ-AAAAAA"}
    )
    
    mock_execute_res = MagicMock()
    mock_execute_res.all.return_value = [(m_inquiry, m_buyer, m_user, 2)]
    mock_session.execute.return_value = mock_execute_res

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.get("/admin/api/inquiries")
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 1
    assert data[0]["short_code"] == "YQ-AAAAAA"
    assert data[0]["buyer_name"] == "Ankit Patel"
    assert data[0]["quotes_received"] == 2

    client.app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_create_supplier(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()
    
    # Mock search for user and supplier profile
    mock_user_res = MagicMock()
    mock_user_res.scalar_one_or_none.return_value = None # user not found
    
    mock_supp_res = MagicMock()
    mock_supp_res.scalar_one_or_none.return_value = None # supplier profile not found
    
    mock_session.execute.side_effect = [mock_user_res, mock_supp_res]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    supplier_payload = {
        "shop_name": "Modern Fasteners",
        "contact_name": "Sanjay",
        "phone": "919900990099",
        "location": "Vatva",
        "categories": ["fasteners"],
        "products": ["washers"],
        "materials": ["brass"],
        "minimum_order_qty": 500,
        "delivery_available": True
    }

    res = client.post("/admin/api/suppliers/create", json=supplier_payload)
    assert res.status_code == 200
    assert res.json()["status"] == "success"

    client.app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_get_buyers(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()

    m_user = User(id="user-b1", phone="919111111111", name="Ravi Shah", is_active=True)
    m_buyer = Buyer(
        id="buyer-b1", user_id="user-b1",
        business_name="Shah Industries", location="Surat", industry_type="manufacturing",
        metadata_json={}
    )
    import datetime
    m_buyer.created_at = datetime.datetime(2024, 1, 15, tzinfo=datetime.timezone.utc)

    mock_execute_res = MagicMock()
    mock_execute_res.all.return_value = [(m_buyer, m_user, 5)]
    mock_session.execute.return_value = mock_execute_res

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.get("/admin/api/buyers")
    assert res.status_code == 200
    data = res.json()
    assert len(data) == 1
    assert data[0]["business_name"] == "Shah Industries"
    assert data[0]["phone"] == "919111111111"
    assert data[0]["inquiries_count"] == 5

    client.app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_approve_supplier(client, mock_outbound_queue) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()

    mock_supplier = Supplier(
        id="sup-1", user_id="user-s1", shop_name="Test Fasteners",
        categories=[], products=[], materials=[], cities_served=[],
        is_active=False, metadata_json={"verification_status": "in_review"}
    )
    mock_user = User(id="user-s1", phone="919222222222", role="unknown", is_active=False)

    mock_session.get.side_effect = [mock_supplier, mock_user]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post("/admin/api/suppliers/sup-1/approve")
    assert res.status_code == 200
    assert res.json()["status"] == "success"
    assert mock_supplier.is_active is True
    assert mock_supplier.metadata_json["verification_status"] == "approved"
    mock_outbound_queue.enqueue.assert_called_once_with(
        "app.workers.tasks.send_buyer_message",
        "919222222222",
        "Your Yaar supplier profile is approved and active.\n\n"
        "Starting credit balance: 0\n\n"
        "Type inbox to view open sourcing requests, or type status to review your supplier status."
    )

    client.app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_activate_supplier(client, mock_outbound_queue) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()

    mock_supplier = Supplier(
        id="sup-2", user_id="user-s2", shop_name="Inactive Fasteners",
        categories=[], products=[], materials=[], cities_served=[],
        is_active=False, metadata_json={"verification_status": "approved"}
    )
    mock_user = User(id="user-s2", phone="919333333333", is_active=False)

    mock_session.get.side_effect = [mock_supplier, mock_user]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post("/admin/api/suppliers/sup-2/activate")
    assert res.status_code == 200
    assert res.json()["status"] == "success"
    assert mock_supplier.is_active is True
    assert mock_user.is_active is True
    mock_outbound_queue.enqueue.assert_called_once_with(
        "app.workers.tasks.send_buyer_message",
        "919333333333",
        "Your Yaar supplier account has been activated! You will begin receiving new sourcing inquiries on WhatsApp."
    )

    client.app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_deactivate_supplier(client, mock_outbound_queue) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()

    mock_supplier = Supplier(
        id="sup-3", user_id="user-s3", shop_name="Active Fasteners",
        categories=[], products=[], materials=[], cities_served=[],
        is_active=True, metadata_json={"verification_status": "approved"}
    )
    mock_user = User(id="user-s3", phone="919444444444", is_active=True)

    mock_session.get.side_effect = [mock_supplier, mock_user]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post("/admin/api/suppliers/sup-3/deactivate")
    assert res.status_code == 200
    assert res.json()["status"] == "success"
    assert mock_supplier.is_active is False
    assert mock_user.is_active is False
    mock_outbound_queue.enqueue.assert_called_once_with(
        "app.workers.tasks.send_buyer_message",
        "919444444444",
        "Your Yaar supplier account has been deactivated. You will no longer receive new sourcing inquiries on WhatsApp."
    )

    client.app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_dashboard_includes_new_metrics(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()
    
    def make_scalar(val):
        m = MagicMock()
        m.scalar.return_value = val
        return m

    mock_session.execute.side_effect = [
        make_scalar(10),   # total_inquiries
        make_scalar(5),    # open_inquiries
        make_scalar(3),    # quotes_today
        make_scalar(4),    # suppliers_onboarded
        make_scalar(2),    # buyer_inquiries_today
        MagicMock(**{"all.return_value": []}),  # routes for avg response
        make_scalar(3),    # waiting_replies
        make_scalar(1),    # human_review_count
        make_scalar(2),    # pending_supplier_registrations
        make_scalar(7),    # total_buyers
        make_scalar(8),    # routed_inquiries
        make_scalar(6),    # inquiries_with_quotes
        make_scalar(2),    # completed_inquiries
        make_scalar(9),    # total_current_quotes
    ]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.get("/admin/api/dashboard")
    assert res.status_code == 200
    data = res.json()
    assert data["pending_supplier_registrations"] == 2
    assert data["total_buyers"] == 7

    client.app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_activate_buyer(client, mock_outbound_queue) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()

    mock_buyer = Buyer(
        id="buy-1", user_id="user-b1", business_name="Shah Industries",
        location="Surat", industry_type="manufacturing", metadata_json={}
    )
    mock_user = User(id="user-b1", phone="919111111111", is_active=False)

    mock_session.get.side_effect = [mock_buyer, mock_user]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post("/admin/api/buyers/buy-1/activate")
    assert res.status_code == 200
    assert res.json()["status"] == "success"
    assert mock_user.is_active is True
    mock_outbound_queue.enqueue.assert_called_once_with(
        "app.workers.tasks.send_buyer_message",
        "919111111111",
        "Your Yaar buyer account has been activated! You can now submit new sourcing inquiries on WhatsApp."
    )

    client.app.dependency_overrides.clear()

@pytest.mark.asyncio
async def test_deactivate_buyer(client, mock_outbound_queue) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()

    mock_buyer = Buyer(
        id="buy-2", user_id="user-b2", business_name="Patel Fasteners",
        location="Baroda", industry_type="fasteners", metadata_json={}
    )
    mock_user = User(id="user-b2", phone="919222222222", is_active=True)

    mock_session.get.side_effect = [mock_buyer, mock_user]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post("/admin/api/buyers/buy-2/deactivate")
    assert res.status_code == 200
    assert res.json()["status"] == "success"
    assert mock_user.is_active is False
    mock_outbound_queue.enqueue.assert_called_once_with(
        "app.workers.tasks.send_buyer_message",
        "919222222222",
        "Your Yaar buyer account has been deactivated. You will no longer be able to submit sourcing inquiries on WhatsApp."
    )

    client.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_admin_api_production_fallback(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()

    mock_buyer = Buyer(
        id="buy-3", user_id="user-b3", business_name="Girish Metal",
        location="Rajkot", industry_type="metals", metadata_json={}
    )
    mock_user = User(id="user-b3", phone="919888888888", is_active=True)

    mock_session.get.side_effect = [mock_buyer, mock_user]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    with patch("app.api.routes.admin.outbound_queue", None):
        with patch("app.workers.tasks._send_buyer_message", new_callable=AsyncMock) as mock_send:
            res = client.post("/admin/api/buyers/buy-3/deactivate")
            assert res.status_code == 200
            assert res.json()["status"] == "success"
            assert mock_user.is_active is False
            
            mock_send.assert_called_once_with(
                "919888888888",
                "Your Yaar buyer account has been deactivated. You will no longer be able to submit sourcing inquiries on WhatsApp."
            )

    client.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_admin_get_credit_system_setting(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )
    from app.core.database import get_session
    from app.models.system_setting import SystemSetting
    
    mock_session = AsyncMock()
    client.app.dependency_overrides[get_session] = lambda: mock_session
    
    # Test setting not found (default to enabled: True)
    mock_execute_res = MagicMock()
    mock_execute_res.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = mock_execute_res
    
    res = client.get("/admin/api/settings/credit-system")
    assert res.status_code == 200
    assert res.json() == {"enabled": True}
    
    # Test setting found as disabled
    mock_setting = SystemSetting(key="credit_system_enabled", value="false")
    mock_execute_res.scalar_one_or_none.return_value = mock_setting
    
    res = client.get("/admin/api/settings/credit-system")
    assert res.status_code == 200
    assert res.json() == {"enabled": False}
    
    client.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_admin_update_credit_system_setting(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )
    from app.core.database import get_session
    from app.models.system_setting import SystemSetting
    
    mock_session = AsyncMock()
    client.app.dependency_overrides[get_session] = lambda: mock_session
    
    # Test setting update when setting does not exist initially
    mock_execute_res = MagicMock()
    mock_execute_res.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = mock_execute_res
    
    res = client.post("/admin/api/settings/credit-system", json={"enabled": False})
    assert res.status_code == 200
    assert res.json() == {"status": "success", "enabled": False}
    mock_session.add.assert_called_once()
    mock_session.commit.assert_called_once()
    
    # Test setting update when setting already exists
    mock_session.reset_mock()
    mock_setting = SystemSetting(key="credit_system_enabled", value="true")
    mock_execute_res.scalar_one_or_none.return_value = mock_setting
    
    res = client.post("/admin/api/settings/credit-system", json={"enabled": False})
    assert res.status_code == 200
    assert res.json() == {"status": "success", "enabled": False}
    assert mock_setting.value == "false"
    mock_session.add.assert_not_called()
    mock_session.commit.assert_called_once()
    
    client.app.dependency_overrides.clear()
