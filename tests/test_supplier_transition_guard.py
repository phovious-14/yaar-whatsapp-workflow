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
from app.models.supplier_promotion import SupplierPromotion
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
    assert "Complete the staging supplier" in exc.value.detail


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
async def test_release_copies_staging_snapshot_and_switches_routing_immediately() -> None:
    rule = WhatsAppRoutingRule(
        id="33333333-3333-4333-8333-333333333333",
        country_code="91",
        national_number="9876543210",
        phone_e164="919876543210",
        target_environment="staging",
        label="QA Supplier",
        enabled=True,
    )
    profile = {
        "source_supplier_id": "66666666-6666-4666-8666-666666666666",
        "phone_e164": "919876543210",
        "user": {"name": "Supplier Owner", "language": "en"},
        "supplier": {
            "shop_name": "Staging Fasteners",
            "location": "Ahmedabad",
            "categories": ["fasteners"],
            "products": ["Hex bolts"],
            "materials": ["SS304"],
            "minimum_order_qty": None,
            "delivery_available": True,
            "cities_served": ["Ahmedabad"],
            "notes": "Verified in staging",
            "metadata": {"gstin": "24ABCDE1234F1Z5"},
        },
        "place": {
            "latitude": 23.0225,
            "longitude": 72.5714,
            "formatted_address": "Ahmedabad, Gujarat",
            "service_radius_km": 35,
        },
        "offerings": [
            {
                "catalog_product_id": "hex-bolts",
                "product_key": "bolts",
                "product_name": "Hex bolts",
                "capabilities": {"material": ["SS304"]},
                "is_active": True,
            }
        ],
    }
    promotion = SupplierPromotion(
        id="77777777-7777-4777-8777-777777777777",
        routing_rule_id=rule.id,
        phone_e164=rule.phone_e164,
        source_supplier_id=profile["source_supplier_id"],
        source_revision="revision-1",
        status="ready",
        snapshot_json=profile,
        readiness_json={"source_ready": True, "checks": []},
        conflicts_json=[],
    )
    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = None
    supplier_result = MagicMock()
    supplier_result.scalar_one_or_none.return_value = None
    session = AsyncMock()
    added: list[object] = []

    def add_record(record: object) -> None:
        if isinstance(record, User) and not record.id:
            record.id = "44444444-4444-4444-8444-444444444444"
        if isinstance(record, Supplier) and not record.id:
            record.id = "55555555-5555-4555-8555-555555555555"
        added.append(record)

    session.add = MagicMock(side_effect=add_record)
    async def get_record(model, _record_id):
        if model is WhatsAppRoutingRule:
            return rule
        if model is SupplierPromotion:
            return promotion
        return None

    session.get.side_effect = get_record
    session.execute.side_effect = [user_result, supplier_result]

    with (
        patch("app.api.admin_routes.whatsapp_routing.settings.app_env", "production"),
        patch(
            "app.api.admin_routes.whatsapp_routing.load_staging_supplier_snapshot",
            AsyncMock(
                return_value={
                    "source_revision": "revision-1",
                    "ready": True,
                    "profile": profile,
                }
            ),
        ),
        patch(
            "app.api.admin_routes.whatsapp_routing._production_promotion_conflicts",
            AsyncMock(return_value=[]),
        ),
        patch(
            "app.api.admin_routes.whatsapp_routing.upsert_primary_supplier_place",
            AsyncMock(),
        ) as upsert_place,
        patch(
            "app.api.admin_routes.whatsapp_routing.replace_supplier_offerings",
            AsyncMock(),
        ) as replace_offerings,
        patch(
            "app.api.admin_routes.whatsapp_routing.acknowledge_staging_supplier_promotion",
            AsyncMock(return_value=True),
        ),
    ):
        response = await release_whatsapp_routing_rule(
            rule.id,
            ReleaseWhatsAppRoutingRulePayload(
                promotion_id=promotion.id,
                confirm_profile_transfer=True,
                notes="QA completed",
            ),
            session,
            True,
        )

    assert response["status"] == "released"
    assert rule.target_environment == "production"
    assert rule.status_forward_until is None
    user = next(record for record in added if isinstance(record, User))
    supplier = next(record for record in added if isinstance(record, Supplier))
    assert user.is_active is True
    assert supplier.is_active is True
    assert supplier.shop_name == "Staging Fasteners"
    assert supplier.metadata_json["source_staging_supplier_id"] == profile["source_supplier_id"]
    assert supplier.metadata_json["verification_status"] == "approved"
    assert promotion.status == "completed"
    upsert_place.assert_awaited_once()
    replace_offerings.assert_awaited_once()
    session.commit.assert_awaited_once()
