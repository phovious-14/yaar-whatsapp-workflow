from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api.routes import admin as admin_routes
from app.api.routes.admin import (
    ReleaseWhatsAppRoutingRulePayload,
    _assert_staging_tester_identity,
    _assert_supplier_phone_can_activate,
    release_whatsapp_routing_rule,
)
from app.api.routes.internal import list_whatsapp_testers
from app.models.user import Supplier, User, UserRole
from app.models.whatsapp_routing_rule import WhatsAppRoutingRule
from app.services.production_tester_directory import ProductionTesterDirectory


@pytest.mark.asyncio
async def test_production_activation_rejects_staging_owned_phone() -> None:
    with (
        patch("app.api.routes.admin.settings.app_env", "production"),
        patch.object(
            admin_routes.whatsapp_routing_registry,
            "decision_for_phone",
            AsyncMock(return_value="staging"),
        ),
    ):
        with pytest.raises(HTTPException) as exc:
            await _assert_supplier_phone_can_activate(AsyncMock(), "919876543210")

    assert exc.value.status_code == 409
    assert "Save the production supplier as a draft" in exc.value.detail


@pytest.mark.asyncio
async def test_staging_supplier_requires_active_production_tester() -> None:
    directory = ProductionTesterDirectory(
        items=[{"phone_e164": "919876543210", "selectable": True}],
    )
    with (
        patch("app.api.routes.admin.settings.app_env", "staging"),
        patch(
            "app.api.routes.admin.load_production_testers",
            AsyncMock(return_value=directory),
        ),
    ):
        await _assert_staging_tester_identity("919876543210")
        with pytest.raises(HTTPException) as exc:
            await _assert_staging_tester_identity("919000000000")

    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_internal_directory_marks_expired_number_quarantined() -> None:
    active = WhatsAppRoutingRule(
        id="11111111-1111-4111-8111-111111111111",
        country_code="91",
        national_number="9876543210",
        phone_e164="919876543210",
        target_environment="staging",
        label="QA Supplier",
        enabled=True,
        expires_at=datetime.now(UTC) + timedelta(days=2),
    )
    expired = WhatsAppRoutingRule(
        id="22222222-2222-4222-8222-222222222222",
        country_code="91",
        national_number="9000000000",
        phone_e164="919000000000",
        target_environment="staging",
        label="Old QA",
        enabled=True,
        expires_at=datetime.now(UTC) - timedelta(minutes=1),
    )
    result = MagicMock()
    result.scalars.return_value.all.return_value = [active, expired]
    session = AsyncMock()
    session.execute.return_value = result

    with patch("app.api.routes.internal.settings.app_env", "local"):
        response = await list_whatsapp_testers(session)

    assert response["items"][0]["selectable"] is True
    assert response["items"][1]["routing_state"] == "quarantined"
    assert response["items"][1]["selectable"] is False


@pytest.mark.asyncio
async def test_release_atomically_activates_complete_production_draft() -> None:
    rule = WhatsAppRoutingRule(
        id="33333333-3333-4333-8333-333333333333",
        country_code="91",
        national_number="9876543210",
        phone_e164="919876543210",
        target_environment="staging",
        label="QA Supplier",
        enabled=True,
    )
    user = User(
        id="44444444-4444-4444-8444-444444444444",
        phone="919876543210",
        role=UserRole.supplier,
        is_active=False,
    )
    supplier = Supplier(
        id="55555555-5555-4555-8555-555555555555",
        user_id=user.id,
        shop_name="Ready Fasteners",
        location="Ahmedabad",
        products=["Hex bolts"],
        is_active=False,
        metadata_json={
            "verification_status": "pending",
            "gps": {"latitude": 23.0225, "longitude": 72.5714},
        },
    )
    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = user
    supplier_result = MagicMock()
    supplier_result.scalar_one_or_none.return_value = supplier
    session = AsyncMock()
    session.add = MagicMock()
    session.get.return_value = rule
    session.execute.side_effect = [user_result, supplier_result]

    with patch("app.api.routes.admin.settings.app_env", "production"):
        response = await release_whatsapp_routing_rule(
            rule.id,
            ReleaseWhatsAppRoutingRulePayload(
                confirm_no_active_staging_work=True,
                notes="QA completed",
            ),
            session,
            True,
        )

    assert response["status"] == "released"
    assert rule.target_environment == "production"
    assert user.is_active is True
    assert supplier.is_active is True
    assert supplier.metadata_json["verification_status"] == "approved"
    session.commit.assert_awaited_once()
