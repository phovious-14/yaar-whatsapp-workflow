import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from app.core.config import settings
from app.contracts.admin_supplier_editor import ADMIN_SUPPLIER_EDITOR_CONTRACT_VERSION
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


def test_admin_supplier_editor_contract_is_authenticated_and_versioned(client) -> None:
    unauthorized = client.get("/admin/api/contracts/supplier-editor")
    assert unauthorized.status_code == 401

    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )
    response = client.get("/admin/api/contracts/supplier-editor")

    assert response.status_code == 200
    assert response.json()["name"] == "admin_supplier_editor"
    assert response.json()["version"] == ADMIN_SUPPLIER_EDITOR_CONTRACT_VERSION
    assert "atomic_supplier_profile_save" in response.json()["features"]
    assert "supplier_capability_variants" in response.json()["features"]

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


def test_supplier_onboarding_options(client) -> None:
    from app.core.database import get_session

    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )

    specification_result = MagicMock()
    specification_result.mappings.return_value = [
        {"id": "spec-screws", "product_key": "screws", "status": "published"}
    ]
    mock_session = AsyncMock()
    mock_session.execute.return_value = specification_result
    client.app.dependency_overrides[get_session] = lambda: mock_session

    try:
        res = client.get("/admin/api/supplier-onboarding/options")
    finally:
        client.app.dependency_overrides.clear()

    assert res.status_code == 200
    assert mock_session.execute.await_count == 2
    data = res.json()
    assert {item["id"] for item in data["business_types"]} >= {"manufacturer", "stockist"}
    products = [
        product
        for group in data["product_groups"]
        for product in group["products"]
    ]
    socket_head = next(product for product in products if product["id"] == "socket-head-screws")
    assert "allen bolts" in socket_head["aliases"]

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
async def test_create_supplier(client, monkeypatch) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()
    
    # Mock search for user and supplier profile
    mock_session.add = MagicMock()
    mock_user_res = MagicMock()
    mock_user_res.scalar_one_or_none.return_value = None # user not found
    
    mock_supp_res = MagicMock()
    mock_supp_res.scalar_one_or_none.return_value = None # supplier profile not found
    
    mock_session.execute.side_effect = [mock_user_res, mock_supp_res]

    from app.core.database import get_session
    monkeypatch.setattr("app.api.routes.admin._assert_product_schemas_ready", AsyncMock())
    monkeypatch.setattr("app.api.routes.admin.replace_supplier_offerings", AsyncMock())
    client.app.dependency_overrides[get_session] = lambda: mock_session

    supplier_payload = {
        "shop_name": "Modern Fasteners",
        "contact_name": "Sanjay",
        "phone": "919900990099",
        "location": "Vatva",
        "gps": {"latitude": 22.958, "longitude": 72.632, "accuracy": 12},
        "service_radius_km": 35,
        "business_type": "stockist",
        "product_ids": ["plain-washers", "socket-head-screws"],
        "custom_products": ["Security screws"],
        "materials": ["brass"],
        "minimum_order_qty": "500",
        "delivery_available": True,
        "action": "activate",
    }

    res = client.post("/admin/api/suppliers/create", json=supplier_payload)
    assert res.status_code == 200
    assert res.json()["status"] == "success"
    added_supplier = next(
        call.args[0]
        for call in mock_session.add.call_args_list
        if isinstance(call.args[0], Supplier)
    )
    assert added_supplier.minimum_order_qty == 500
    assert isinstance(added_supplier.minimum_order_qty, int)
    assert added_supplier.products == ["Plain washers", "Socket head screws", "Security screws"]
    assert added_supplier.categories == ["fasteners"]
    assert added_supplier.metadata_json["business_type"] == "stockist"
    assert added_supplier.metadata_json["onboarding_status"] == "active"
    assert added_supplier.metadata_json["gps"]["latitude"] == 22.958
    assert added_supplier.metadata_json["service_radius_km"] == 35
    assert added_supplier.is_active is True

    invalid_payload = {**supplier_payload, "minimum_order_qty": "500 pcs"}
    invalid_res = client.post("/admin/api/suppliers/create", json=invalid_payload)
    assert invalid_res.status_code == 422

    invalid_path_res = client.get("/admin/api/suppliers/create")
    assert invalid_path_res.status_code == 422

    unknown_product_res = client.post(
        "/admin/api/suppliers/create",
        json={**supplier_payload, "product_ids": ["not-a-fastener"]},
    )
    assert unknown_product_res.status_code == 422

    client.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_supplier_draft_allows_products_to_be_completed_later(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    no_user = MagicMock()
    no_user.scalar_one_or_none.return_value = None
    no_supplier = MagicMock()
    no_supplier.scalar_one_or_none.return_value = None
    mock_session.execute.side_effect = [no_user, no_supplier]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post(
        "/admin/api/suppliers/create",
        json={
            "phone": "+91 99009 90098",
            "shop_name": "Draft Fasteners",
            "action": "save_draft",
            "onboarding_step": 2,
        },
    )

    assert res.status_code == 200
    assert res.json()["onboarding_status"] == "draft"
    added_supplier = next(
        call.args[0]
        for call in mock_session.add.call_args_list
        if isinstance(call.args[0], Supplier)
    )
    added_user = next(
        call.args[0]
        for call in mock_session.add.call_args_list
        if isinstance(call.args[0], User)
    )
    assert added_supplier.is_active is False
    assert added_supplier.metadata_json["verification_status"] == "pending"
    assert added_supplier.metadata_json["onboarding_step"] == 2
    assert added_user.phone == "919900990098"
    assert added_user.is_active is False

    client.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_create_supplier_rejects_duplicate_phone(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )
    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    existing_user = User(
        id="44444444-4444-4444-8444-444444444444",
        phone="919900990097",
        role=UserRole.supplier,
        is_active=True,
    )
    existing_supplier = Supplier(
        id="55555555-5555-4555-8555-555555555555",
        user_id=existing_user.id,
        shop_name="Existing Fasteners",
        products=["Hex bolts"],
    )
    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = existing_user
    supplier_result = MagicMock()
    supplier_result.scalar_one_or_none.return_value = existing_supplier
    mock_session.execute.side_effect = [user_result, supplier_result]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post(
        "/admin/api/suppliers/create",
        json={
            "phone": "+91 99009 90097",
                "shop_name": "Duplicate Fasteners",
                "location": "Ahmedabad",
                "gps": {"latitude": 23.0225, "longitude": 72.5714},
                "product_ids": ["hex-bolts"],
            "action": "activate",
        },
    )

    assert res.status_code == 409
    assert res.json()["detail"] == "Supplier profile already exists for this phone number"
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
    mock_session.add = MagicMock()

    mock_supplier = Supplier(
        id="11111111-1111-4111-8111-111111111111", user_id="user-s1", shop_name="Test Fasteners",
        location="Ahmedabad", categories=["fasteners"], products=["Hex bolts"], materials=[], cities_served=[],
        is_active=False, metadata_json={
            "verification_status": "in_review",
            "gps": {"latitude": 23.0225, "longitude": 72.5714},
        }
    )
    mock_user = User(id="user-s1", phone="919222222222", role="unknown", is_active=False)

    mock_session.get.side_effect = [mock_supplier, mock_user]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post("/admin/api/suppliers/11111111-1111-4111-8111-111111111111/approve")
    assert res.status_code == 200
    assert res.json()["status"] == "success"
    assert mock_supplier.is_active is True
    assert mock_supplier.metadata_json["verification_status"] == "approved"
    mock_outbound_queue.enqueue.assert_called_once_with(
        "app.workers.tasks.send_buyer_message",
        "919222222222",
        "Your Yaar supplier profile is approved and active.\n\n"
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
    mock_session.add = MagicMock()

    mock_supplier = Supplier(
        id="22222222-2222-4222-8222-222222222222", user_id="user-s2", shop_name="Inactive Fasteners",
        location="Ahmedabad", categories=["fasteners"], products=["Hex bolts"], materials=[], cities_served=[],
        is_active=False, metadata_json={
            "verification_status": "approved",
            "gps": {"latitude": 23.0225, "longitude": 72.5714},
        }
    )
    mock_user = User(id="user-s2", phone="919333333333", is_active=False)

    mock_session.get.side_effect = [mock_supplier, mock_user]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post("/admin/api/suppliers/22222222-2222-4222-8222-222222222222/activate")
    assert res.status_code == 200
    assert res.json()["status"] == "success"
    assert mock_supplier.is_active is True
    assert mock_supplier.metadata_json["onboarding_status"] == "active"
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
    mock_session.add = MagicMock()

    mock_supplier = Supplier(
        id="33333333-3333-4333-8333-333333333333", user_id="user-s3", shop_name="Active Fasteners",
        categories=[], products=[], materials=[], cities_served=[],
        is_active=True, metadata_json={"verification_status": "approved"}
    )
    mock_user = User(id="user-s3", phone="919444444444", is_active=True)

    mock_session.get.side_effect = [mock_supplier, mock_user]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    res = client.post("/admin/api/suppliers/33333333-3333-4333-8333-333333333333/deactivate")
    assert res.status_code == 200
    assert res.json()["status"] == "success"
    assert mock_supplier.is_active is False
    assert mock_supplier.metadata_json["onboarding_status"] == "paused"
    assert mock_user.is_active is False
    mock_outbound_queue.enqueue.assert_not_called()
    mock_session.execute.assert_awaited_once()

    client.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_guided_supplier_edit_activates_draft_and_saves_capabilities(client, monkeypatch) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )
    supplier = Supplier(
        id="66666666-6666-4666-8666-666666666666",
        user_id="user-guided-edit",
        shop_name="Draft Fasteners",
        location="Ahmedabad",
        categories=["fasteners"],
        products=[],
        materials=[],
        cities_served=[],
        is_active=False,
        metadata_json={
            "verification_status": "pending",
            "onboarding_status": "draft",
            "onboarding_step": 2,
            "gps": {"latitude": 23.0225, "longitude": 72.5714},
        },
    )
    user = User(id="user-guided-edit", phone="919811111111", role=UserRole.supplier, is_active=False)
    mock_session = AsyncMock()
    mock_session.get.side_effect = [supplier, user]
    monkeypatch.setattr("app.api.routes.admin._assert_supplier_phone_can_activate", AsyncMock())
    monkeypatch.setattr("app.api.routes.admin._assert_product_schemas_ready", AsyncMock())
    monkeypatch.setattr("app.api.routes.admin.primary_supplier_place", AsyncMock(return_value=None))
    replace_offerings = AsyncMock(return_value=[])
    monkeypatch.setattr("app.api.routes.admin.replace_supplier_offerings", replace_offerings)

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session
    response = client.post(
        "/admin/api/suppliers/66666666-6666-4666-8666-666666666666/update",
        json={
            "action": "activate",
            "onboarding_step": 3,
            "business_type": "stockist",
            "product_ids": ["hex-bolts"],
            "product_capabilities": {"hex-bolts": {"material": ["SS 304"]}},
        },
    )

    assert response.status_code == 200
    assert supplier.is_active is True
    assert user.is_active is True
    assert supplier.metadata_json["onboarding_status"] == "active"
    assert supplier.metadata_json["onboarding_step"] == 3
    assert supplier.metadata_json["business_type"] == "stockist"
    replace_offerings.assert_awaited_once()
    client.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_remove_supplier_is_staging_only_and_requires_onboarding(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )

    mock_session = AsyncMock()
    mock_session.add = MagicMock()
    execute_result = MagicMock()
    execute_result.scalar_one_or_none.return_value = None
    mock_session.execute.return_value = execute_result
    supplier = Supplier(
        id="44444444-4444-4444-8444-444444444444",
        user_id="user-s4",
        shop_name="Disposable Test Supplier",
        is_active=False,
    )
    user = User(
        id="user-s4",
        phone="919555555555",
        role=UserRole.supplier,
        is_active=False,
    )
    mock_session.get.side_effect = [supplier, user]

    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    with patch("app.api.routes.admin.settings.app_env", "staging"):
        res = client.delete(
            "/admin/api/suppliers/44444444-4444-4444-8444-444444444444"
        )

    assert res.status_code == 200
    assert res.json() == {
        "status": "success",
        "supplier_id": "44444444-4444-4444-8444-444444444444",
        "requires_onboarding": True,
    }
    assert user.is_active is False
    assert mock_session.execute.await_count == 8
    mock_session.commit.assert_awaited_once()

    client.app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_remove_supplier_is_blocked_outside_staging(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )
    mock_session = AsyncMock()
    from app.core.database import get_session
    client.app.dependency_overrides[get_session] = lambda: mock_session

    with patch("app.api.routes.admin.settings.app_env", "production"):
        res = client.delete(
            "/admin/api/suppliers/44444444-4444-4444-8444-444444444444"
        )

    assert res.status_code == 403
    mock_session.get.assert_not_awaited()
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


def test_admin_credit_system_routes_are_removed(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password}
    )
    res = client.get("/admin/api/settings/credit-system")
    assert res.status_code == 404
    assert client.get("/admin/api/credits/transactions").status_code == 404


@pytest.mark.asyncio
async def test_admin_update_credit_system_setting(client) -> None:
    pytest.skip("Credit system admin setting was removed from the product surface")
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


def test_whatsapp_routing_settings_are_production_only(client) -> None:
    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )

    with patch("app.api.routes.admin.settings.app_env", "staging"):
        res = client.get("/admin/api/settings/whatsapp-routing")

    assert res.status_code == 409
    assert "production ingress" in res.json()["detail"]


def test_admin_lists_whatsapp_routing_rules(client) -> None:
    from app.core.database import get_session
    from app.models.whatsapp_routing_rule import WhatsAppRoutingRule

    client.post(
        "/admin/api/login",
        json={"username": settings.admin_username, "password": settings.admin_password},
    )
    rule = WhatsAppRoutingRule(
        id="4e59c0c9-e65c-4ad4-8465-2634b0c42f39",
        country_code="91",
        national_number="9876543210",
        phone_e164="919876543210",
        target_environment="staging",
        label="Android QA",
        enabled=True,
    )
    result = MagicMock()
    result.scalars.return_value.all.return_value = [rule]
    session = AsyncMock()
    session.execute.return_value = result
    client.app.dependency_overrides[get_session] = lambda: session

    with (
        patch("app.api.routes.admin.settings.app_env", "production"),
        patch(
            "app.api.admin_routes.whatsapp_routing.load_staging_identity_directory",
            AsyncMock(
                return_value={
                    "919876543210": {
                        "type": "supplier",
                        "user_role": "supplier",
                        "supplier_id": "supplier-1",
                        "supplier_shop_name": "Android QA Fasteners",
                        "supplier_active": True,
                        "buyer_id": None,
                        "display_name": "QA Supplier",
                        "can_preview_supplier_release": True,
                        "supplier_release_block_reason": None,
                    }
                }
            ),
        ),
    ):
        res = client.get("/admin/api/settings/whatsapp-routing")

    assert res.status_code == 200
    assert res.json()["active_count"] == 1
    assert res.json()["items"][0]["phone_e164"] == "919876543210"
    assert res.json()["items"][0]["staging_identity"]["type"] == "supplier"
    assert res.json()["items"][0]["staging_identity"]["can_preview_supplier_release"] is True
    client.app.dependency_overrides.clear()
