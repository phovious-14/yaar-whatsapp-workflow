from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.agentic.spec_templates import ProductTemplate, SpecField
from app.services.product_specifications import schema_release_sha256
from app.api.routes import admin as admin_routes
from app.api.routes.admin import (
    ReleaseBuyerRoutingRulePayload,
    ReleaseTestIdentityPayload,
    RollbackTestRoutingRulePayload,
    ReleaseWhatsAppRoutingRulePayload,
    _assert_staging_tester_identity,
    _assert_supplier_phone_can_activate,
    release_whatsapp_buyer,
    release_whatsapp_routing_rule,
    release_whatsapp_test_identity,
    rollback_whatsapp_test_to_staging,
)
from app.api.routes.internal import list_whatsapp_testers
from app.models.product_spec import ProductSchemaRelease
from app.models.user import Buyer, Supplier, User, UserRole
from app.models.supplier_promotion import SupplierPromotion
from app.models.whatsapp_routing_rule import WhatsAppRoutingRule
from app.services.production_tester_directory import ProductionTesterDirectory
from app.services.supplier_promotion import (
    build_staging_buyer_snapshot,
    build_staging_identity_directory,
    restore_staging_test_identity,
)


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
async def test_staging_identity_directory_classifies_profiles_not_tester_labels() -> None:
    supplier_user = User(
        id="11111111-1111-4111-8111-111111111111",
        phone="919276818825",
        name="Supplier Owner",
        role=UserRole.supplier,
        is_active=True,
    )
    buyer_user = User(
        id="22222222-2222-4222-8222-222222222222",
        phone="919974628189",
        name="Buyer Owner",
        role=UserRole.buyer,
        is_active=True,
    )
    supplier = Supplier(
        id="33333333-3333-4333-8333-333333333333",
        user_id=supplier_user.id,
        shop_name="ABC Fasteners",
        is_active=True,
    )
    buyer = Buyer(
        id="44444444-4444-4444-8444-444444444444",
        user_id=buyer_user.id,
    )
    user_result = MagicMock()
    user_result.scalars.return_value = [supplier_user, buyer_user]
    buyer_result = MagicMock()
    buyer_result.scalars.return_value = [buyer]
    supplier_result = MagicMock()
    supplier_result.scalars.return_value = [supplier]
    session = AsyncMock()
    session.execute.side_effect = [user_result, buyer_result, supplier_result]

    directory = await build_staging_identity_directory(
        session,
        ["919276818825", "919974628189", "918154085603"],
    )

    assert directory["919276818825"]["type"] == "supplier"
    assert directory["919276818825"]["can_preview_supplier_release"] is True
    assert directory["919974628189"]["type"] == "buyer"
    assert directory["919974628189"]["can_preview_supplier_release"] is False
    assert directory["919974628189"]["can_preview_buyer_release"] is True
    assert directory["919974628189"]["can_release_test_identity"] is False
    assert directory["918154085603"]["type"] == "unregistered"
    assert directory["918154085603"]["can_release_test_identity"] is True


@pytest.mark.asyncio
async def test_staging_buyer_snapshot_excludes_transaction_history() -> None:
    created_at = datetime.now(UTC) - timedelta(days=2)
    user = User(
        id="11111111-1111-4111-8111-111111111111",
        phone="919974628189",
        name="Buyer Owner",
        role=UserRole.buyer,
        language="hi",
        is_active=True,
        privacy_consent_at=created_at,
        privacy_policy_version="2026-08",
        privacy_consent_source="mobile",
    )
    buyer = Buyer(
        id="22222222-2222-4222-8222-222222222222",
        user_id=user.id,
        business_name="Buyer Works",
        location="Ahmedabad",
        industry_type="fabrication",
        created_at=created_at,
    )
    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = user
    buyer_result = MagicMock()
    buyer_result.scalar_one_or_none.return_value = buyer
    empty_count = MagicMock()
    empty_count.scalar_one.return_value = 0
    session = AsyncMock()
    session.execute.side_effect = [
        user_result,
        buyer_result,
        empty_count,
        empty_count,
        empty_count,
    ]

    snapshot = await build_staging_buyer_snapshot(session, user.phone)

    assert snapshot["ready"] is True
    assert snapshot["profile"]["buyer"] == {
        "business_name": "Buyer Works",
        "location": "Ahmedabad",
        "industry_type": "fabrication",
    }
    assert "inquiries" not in snapshot["profile"]
    assert "quotes" not in snapshot["profile"]
    assert "messages" not in snapshot["profile"]


@pytest.mark.asyncio
async def test_buyer_release_copies_minimal_profile_and_routes_to_production() -> None:
    rule = WhatsAppRoutingRule(
        id="33333333-3333-4333-8333-333333333333",
        country_code="91",
        national_number="9974628189",
        phone_e164="919974628189",
        target_environment="staging",
        label="QA Buyer",
        enabled=True,
    )
    consent_at = datetime.now(UTC) - timedelta(days=1)
    profile = {
        "source_user_id": "11111111-1111-4111-8111-111111111111",
        "source_buyer_id": "22222222-2222-4222-8222-222222222222",
        "phone_e164": rule.phone_e164,
        "user": {
            "name": "Buyer Owner",
            "language": "hi",
            "privacy_consent_at": consent_at.isoformat(),
            "privacy_policy_version": "2026-08",
            "privacy_consent_source": "mobile",
        },
        "buyer": {
            "business_name": "Buyer Works",
            "location": "Ahmedabad",
            "industry_type": "fabrication",
        },
    }
    snapshot = {
        "source_revision": "a" * 64,
        "ready": True,
        "checks": [],
        "profile": profile,
    }
    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = None
    buyer_result = MagicMock()
    buyer_result.scalar_one_or_none.return_value = None
    session = AsyncMock()
    session.execute.side_effect = [user_result, buyer_result]
    added: list[object] = []

    def add_record(record: object) -> None:
        if isinstance(record, User) and not record.id:
            record.id = "44444444-4444-4444-8444-444444444444"
        if isinstance(record, Buyer) and not record.id:
            record.id = "55555555-5555-4555-8555-555555555555"
        added.append(record)

    session.add = MagicMock(side_effect=add_record)
    session.get.return_value = rule

    with (
        patch("app.api.admin_routes.whatsapp_routing.settings.app_env", "production"),
        patch(
            "app.api.admin_routes.whatsapp_routing.load_staging_buyer_snapshot",
            AsyncMock(return_value=snapshot),
        ),
        patch(
            "app.api.admin_routes.whatsapp_routing._production_buyer_conflicts",
            AsyncMock(return_value=[]),
        ),
        patch(
            "app.api.admin_routes.whatsapp_routing.acknowledge_staging_buyer_promotion",
            AsyncMock(return_value=True),
        ),
    ):
        response = await release_whatsapp_buyer(
            rule.id,
            ReleaseBuyerRoutingRulePayload(
                source_revision="a" * 64,
                confirm_profile_transfer=True,
                notes="Buyer QA complete",
            ),
            session,
            True,
        )

    user = next(record for record in added if isinstance(record, User))
    buyer = next(record for record in added if isinstance(record, Buyer))
    assert response["status"] == "released"
    assert response["staging_acknowledged"] is True
    assert rule.target_environment == "production"
    assert user.role == UserRole.buyer
    assert user.privacy_consent_at == consent_at
    assert buyer.business_name == "Buyer Works"
    assert buyer.metadata_json["source_staging_buyer_id"] == profile["source_buyer_id"]
    assert "inquiries" not in buyer.metadata_json
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_tester_only_release_does_not_create_a_production_identity() -> None:
    rule = WhatsAppRoutingRule(
        id="66666666-6666-4666-8666-666666666666",
        country_code="91",
        national_number="8154085603",
        phone_e164="918154085603",
        target_environment="staging",
        label="Android QA",
        enabled=True,
    )
    session = AsyncMock()
    session.get.return_value = rule
    added: list[object] = []
    session.add = MagicMock(side_effect=added.append)

    with (
        patch("app.api.admin_routes.whatsapp_routing.settings.app_env", "production"),
        patch(
            "app.api.admin_routes.whatsapp_routing.load_staging_identity_directory",
            AsyncMock(return_value={rule.phone_e164: {"type": "unregistered"}}),
        ),
    ):
        response = await release_whatsapp_test_identity(
            rule.id,
            ReleaseTestIdentityPayload(confirm_release=True),
            session,
            True,
        )

    assert response["status"] == "released"
    assert rule.target_environment == "production"
    assert not any(isinstance(record, (User, Buyer, Supplier)) for record in added)
    session.execute.assert_not_called()
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_rollback_promoted_buyer_pauses_production_and_restores_staging_route() -> None:
    released_at = datetime.now(UTC) - timedelta(hours=2)
    rule = WhatsAppRoutingRule(
        id="77777777-7777-4777-8777-777777777777",
        country_code="91",
        national_number="9974628189",
        phone_e164="919974628189",
        target_environment="production",
        label="QA Buyer",
        enabled=False,
        released_at=released_at,
        released_by="admin",
    )
    user = User(
        id="88888888-8888-4888-8888-888888888888",
        phone=rule.phone_e164,
        role=UserRole.buyer,
        is_active=True,
    )
    buyer = Buyer(
        id="99999999-9999-4999-8999-999999999999",
        user_id=user.id,
        metadata_json={"source_staging_buyer_id": "source-buyer"},
    )
    snapshot = {
        "source_revision": "b" * 64,
        "ready": True,
        "checks": [{"key": "identity_supported", "label": "Supported", "ok": True, "detail": ""}],
        "profile": {
            "phone_e164": rule.phone_e164,
            "identity_type": "buyer",
            "source_identity_id": "source-buyer",
        },
    }
    assessment = {
        "source_revision": "b" * 64,
        "ready": True,
        "mode": "promoted_buyer",
        "checks": snapshot["checks"],
        "profile": snapshot["profile"],
        "consequences": [],
        "_user": user,
        "_buyer": buyer,
        "_supplier": None,
    }
    session = AsyncMock()
    session.get.return_value = rule
    session.add = MagicMock()

    with (
        patch("app.api.admin_routes.whatsapp_routing.settings.app_env", "production"),
        patch(
            "app.api.admin_routes.whatsapp_routing.load_staging_rollback_snapshot",
            AsyncMock(return_value=snapshot),
        ),
        patch(
            "app.api.admin_routes.whatsapp_routing._production_rollback_assessment",
            AsyncMock(return_value=assessment),
        ),
        patch(
            "app.api.admin_routes.whatsapp_routing.reactivate_staging_test_identity",
            AsyncMock(return_value=True),
        ) as restore_staging,
    ):
        response = await rollback_whatsapp_test_to_staging(
            rule.id,
            RollbackTestRoutingRulePayload(
                source_revision="b" * 64,
                confirm_rollback=True,
                expires_in_days=30,
                notes="More buyer testing required",
            ),
            session,
            True,
        )

    assert response["status"] == "rolled_back"
    assert response["mode"] == "promoted_buyer"
    assert rule.target_environment == "staging"
    assert rule.enabled is True
    assert rule.released_at is None
    assert rule.expires_at > datetime.now(UTC) + timedelta(days=29)
    assert user.is_active is False
    assert buyer.metadata_json["promotion_status"] == "rolled_back_to_staging"
    restore_staging.assert_awaited_once_with(
        rule.phone_e164,
        expected_identity_type="buyer",
        expected_source_identity_id="source-buyer",
    )
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_rollback_stops_before_staging_reactivation_when_production_work_exists() -> None:
    rule = WhatsAppRoutingRule(
        id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        country_code="91",
        national_number="9276818825",
        phone_e164="919276818825",
        target_environment="production",
        enabled=False,
        released_at=datetime.now(UTC),
    )
    snapshot = {
        "source_revision": "c" * 64,
        "ready": True,
        "profile": {
            "phone_e164": rule.phone_e164,
            "identity_type": "supplier",
            "source_identity_id": "source-supplier",
        },
    }
    blocked = {
        "source_revision": "c" * 64,
        "ready": False,
        "mode": "promoted_supplier",
        "checks": [
            {
                "key": "production_work",
                "label": "No active production supplier work",
                "ok": False,
                "detail": "1 active production request(s) still involve this supplier",
            }
        ],
        "profile": snapshot["profile"],
        "_user": None,
        "_buyer": None,
        "_supplier": None,
    }
    session = AsyncMock()
    session.get.return_value = rule

    with (
        patch("app.api.admin_routes.whatsapp_routing.settings.app_env", "production"),
        patch(
            "app.api.admin_routes.whatsapp_routing.load_staging_rollback_snapshot",
            AsyncMock(return_value=snapshot),
        ),
        patch(
            "app.api.admin_routes.whatsapp_routing._production_rollback_assessment",
            AsyncMock(return_value=blocked),
        ),
        patch(
            "app.api.admin_routes.whatsapp_routing.reactivate_staging_test_identity",
            AsyncMock(),
        ) as restore_staging,
    ):
        with pytest.raises(HTTPException) as exc:
            await rollback_whatsapp_test_to_staging(
                rule.id,
                RollbackTestRoutingRulePayload(
                    source_revision="c" * 64,
                    confirm_rollback=True,
                ),
                session,
                True,
            )

    assert exc.value.status_code == 409
    assert "active production request" in exc.value.detail
    assert rule.target_environment == "production"
    restore_staging.assert_not_awaited()
    session.commit.assert_not_awaited()


@pytest.mark.asyncio
async def test_rollback_assessment_detects_live_supplier_work() -> None:
    from app.api.admin_routes.whatsapp_routing import _production_rollback_assessment

    rule = WhatsAppRoutingRule(
        id="dddddddd-dddd-4ddd-8ddd-dddddddddddd",
        country_code="91",
        national_number="9276818825",
        phone_e164="919276818825",
        target_environment="production",
        enabled=False,
        released_at=datetime.now(UTC),
    )
    user = User(
        id="eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
        phone=rule.phone_e164,
        role=UserRole.supplier,
        is_active=True,
    )
    supplier = Supplier(
        id="ffffffff-ffff-4fff-8fff-ffffffffffff",
        user_id=user.id,
        shop_name="ABC Fasteners",
        is_active=True,
        metadata_json={"source_staging_supplier_id": "source-supplier"},
    )
    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = user
    buyer_result = MagicMock()
    buyer_result.scalar_one_or_none.return_value = None
    supplier_result = MagicMock()
    supplier_result.scalar_one_or_none.return_value = supplier
    active_count = MagicMock()
    active_count.scalar_one.return_value = 1
    empty_count = MagicMock()
    empty_count.scalar_one.return_value = 0
    session = AsyncMock()
    session.execute.side_effect = [
        user_result,
        buyer_result,
        supplier_result,
        active_count,
        empty_count,
    ]
    snapshot = {
        "source_revision": "d" * 64,
        "ready": True,
        "checks": [{"key": "identity_supported", "label": "Supported", "ok": True, "detail": ""}],
        "profile": {
            "phone_e164": rule.phone_e164,
            "identity_type": "supplier",
            "source_identity_id": "source-supplier",
        },
    }

    assessment = await _production_rollback_assessment(session, rule, snapshot)

    assert assessment["ready"] is False
    work_check = next(check for check in assessment["checks"] if check["key"] == "production_work")
    assert work_check["ok"] is False
    assert "1 active production request" in work_check["detail"]


@pytest.mark.asyncio
async def test_staging_supplier_is_reactivated_by_rollback() -> None:
    user = User(
        id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
        phone="919276818825",
        role=UserRole.supplier,
        is_active=False,
    )
    supplier = Supplier(
        id="cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        user_id=user.id,
        shop_name="ABC Fasteners",
        is_active=False,
        metadata_json={"onboarding_status": "promoted"},
    )
    user_result = MagicMock()
    user_result.scalars.return_value = [user]
    buyer_result = MagicMock()
    buyer_result.scalars.return_value = []
    supplier_result = MagicMock()
    supplier_result.scalars.return_value = [supplier]
    session = AsyncMock()
    session.execute.side_effect = [user_result, buyer_result, supplier_result]

    async def get_record(model, record_id):
        if model is Supplier and record_id == supplier.id:
            return supplier
        if model is User and record_id == user.id:
            return user
        return None

    session.get.side_effect = get_record
    with patch(
        "app.services.supplier_promotion.primary_supplier_place",
        AsyncMock(return_value=None),
    ):
        response = await restore_staging_test_identity(
            session,
            user.phone,
            expected_identity_type="supplier",
            expected_source_identity_id=supplier.id,
        )

    assert response["status"] == "restored"
    assert user.is_active is True
    assert supplier.is_active is True
    assert supplier.metadata_json["promotion_status"] == "rolled_back_to_staging"
    session.commit.assert_awaited_once()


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


def _schema_snapshot(*field_keys: str) -> dict:
    fields = [
        SpecField(key=key, label=key.title(), question=f"What {key}?")
        for key in field_keys
    ]
    return ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        required_fields=list(field_keys),
        fields=fields,
    ).snapshot()


@pytest.mark.asyncio
async def test_promotion_blocks_until_staging_schema_is_pushed_to_production() -> None:
    from app.api.admin_routes.whatsapp_routing import _production_promotion_assessment

    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = None
    session = AsyncMock()
    session.execute.return_value = user_result
    snapshot = _schema_snapshot("diameter", "head_type", "quantity")
    profile = {
        "phone_e164": "919876543210",
        "source_supplier_id": "source-1",
        "supplier": {"metadata": {}},
        "offerings": [
            {
                "catalog_product_id": "hex-bolts",
                "product_key": "bolts",
                "schema_snapshot": snapshot,
                "schema_release_sha256": schema_release_sha256(snapshot),
                "capabilities": {"diameter": ["M8"], "head_type": ["Hex Head"]},
            }
        ],
    }

    with patch(
        "app.api.admin_routes.whatsapp_routing.get_template",
        AsyncMock(return_value=None),
    ):
        assessment = await _production_promotion_assessment(session, profile)

    assert assessment["conflicts"][0]["key"] == "production_schema:hex-bolts"
    assert "Create the production candidate for Hex bolts" in assessment["conflicts"][0]["message"]


@pytest.mark.asyncio
async def test_promotion_requires_exact_schema_and_rejects_unknown_capability() -> None:
    from app.api.admin_routes.whatsapp_routing import _production_promotion_assessment

    production_template = ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        required_fields=["diameter", "quantity"],
        fields=[
            SpecField(key="diameter", label="Diameter", question="Diameter?"),
            SpecField(key="quantity", label="Quantity", question="Quantity?"),
        ],
    )
    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = None
    session = AsyncMock()
    session.execute.return_value = user_result
    source_snapshot = _schema_snapshot("diameter", "head_type", "quantity")
    offering = {
        "catalog_product_id": "hex-bolts",
        "product_key": "bolts",
        "schema_snapshot": source_snapshot,
        "schema_release_sha256": schema_release_sha256(source_snapshot),
        "capabilities": {"diameter": ["M8"], "head_type": ["Hex Head"]},
    }
    profile = {
        "phone_e164": "919876543210",
        "source_supplier_id": "source-1",
        "supplier": {"metadata": {}},
        "offerings": [offering],
    }

    with patch(
        "app.api.admin_routes.whatsapp_routing.get_template",
        AsyncMock(return_value=production_template),
    ):
        assessment = await _production_promotion_assessment(session, profile)

    assert assessment["conflicts"][0]["key"] == "schema_drift:hex-bolts"
    assert source_snapshot["schema_version"]
    assert "{source_sha256" not in assessment["conflicts"][0]["message"]
    assert schema_release_sha256(source_snapshot)[:12] in assessment["conflicts"][0]["message"]

    production_template = ProductTemplate.from_snapshot(source_snapshot)
    assert production_template is not None
    offering["capabilities"]["invented_field"] = ["value"]
    with patch(
        "app.api.admin_routes.whatsapp_routing.get_template",
        AsyncMock(return_value=production_template),
    ):
        assessment = await _production_promotion_assessment(session, profile)

    assert assessment["conflicts"][0]["key"] == "capabilities:hex-bolts"


@pytest.mark.asyncio
async def test_promotion_blocks_until_candidate_schema_is_activated() -> None:
    from app.api.admin_routes.whatsapp_routing import _production_promotion_assessment

    production_template = ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        required_fields=["diameter", "quantity"],
        fields=[
            SpecField(key="diameter", label="Diameter", question="Diameter?"),
            SpecField(key="quantity", label="Quantity", question="Quantity?"),
        ],
    )
    source_snapshot = _schema_snapshot("diameter", "head_type", "quantity")
    candidate = ProductSchemaRelease(
        source_environment="staging",
        product_key="bolts",
        source_version=3,
        source_schema_sha256=schema_release_sha256(source_snapshot),
        source_snapshot_json=source_snapshot,
        status="candidate",
    )
    user_result = MagicMock()
    user_result.scalar_one_or_none.return_value = None
    release_result = MagicMock()
    release_result.scalar_one_or_none.return_value = candidate
    session = AsyncMock()
    session.execute.side_effect = [user_result, release_result]
    profile = {
        "phone_e164": "919876543210",
        "source_supplier_id": "source-1",
        "supplier": {"metadata": {}},
        "offerings": [
            {
                "catalog_product_id": "hex-bolts",
                "product_key": "bolts",
                "schema_snapshot": source_snapshot,
                "schema_release_sha256": schema_release_sha256(source_snapshot),
                "capabilities": {"diameter": ["M8"], "head_type": ["Hex Head"]},
            }
        ],
    }

    with patch(
        "app.api.admin_routes.whatsapp_routing.get_template",
        AsyncMock(return_value=production_template),
    ):
        assessment = await _production_promotion_assessment(session, profile)

    assert assessment["conflicts"][0]["key"] == "production_candidate_activation:hex-bolts"
    assert "Activate the Hex bolts production candidate" in assessment["conflicts"][0]["message"]


def test_supplier_release_schema_payloads_are_deduplicated_by_spec_family() -> None:
    from app.api.admin_routes.whatsapp_routing import _schema_release_payloads_from_profile

    snapshot = _schema_snapshot("diameter", "head_type", "quantity")
    profile = {
        "offerings": [
            {
                "catalog_product_id": "hex-bolts",
                "product_key": "bolts",
                "schema_snapshot": snapshot,
                "schema_release_sha256": schema_release_sha256(snapshot),
            },
            {
                "catalog_product_id": "carriage-bolts",
                "product_key": "bolts",
                "schema_snapshot": snapshot,
                "schema_release_sha256": schema_release_sha256(snapshot),
            },
        ],
    }

    payloads, errors = _schema_release_payloads_from_profile(profile)

    assert errors == []
    assert len(payloads) == 1
    assert payloads[0]["schema_snapshot"]["product_key"] == "bolts"
    assert payloads[0]["source_schema_sha256"] == schema_release_sha256(snapshot)


def test_supplier_release_schema_payloads_reject_conflicting_family_snapshots() -> None:
    from app.api.admin_routes.whatsapp_routing import _schema_release_payloads_from_profile

    first_snapshot = _schema_snapshot("diameter", "head_type", "quantity")
    second_snapshot = _schema_snapshot("diameter", "length", "quantity")
    profile = {
        "offerings": [
            {
                "catalog_product_id": "hex-bolts",
                "product_key": "bolts",
                "schema_snapshot": first_snapshot,
                "schema_release_sha256": schema_release_sha256(first_snapshot),
            },
            {
                "catalog_product_id": "carriage-bolts",
                "product_key": "bolts",
                "schema_snapshot": second_snapshot,
                "schema_release_sha256": schema_release_sha256(second_snapshot),
            },
        ],
    }

    _payloads, errors = _schema_release_payloads_from_profile(profile)

    assert errors[0]["key"] == "source_schema_conflict:bolts"


def test_supplier_product_release_reports_actionable_schema_state() -> None:
    from app.api.admin_routes.whatsapp_routing import _product_release_dict

    offering = {
        "catalog_product_id": "hex-bolts",
        "product_key": "bolts",
        "product_name": "Hex bolts",
        "schema_version": 3,
        "schema_release_sha256": "abc123",
    }

    needs_candidate = _product_release_dict(
        offering,
        [{"key": "schema_drift:hex-bolts", "message": "Create candidate"}],
    )
    needs_activation = _product_release_dict(
        offering,
        [
            {
                "key": "production_candidate_activation:hex-bolts",
                "message": "Activate candidate",
            }
        ],
    )

    assert needs_candidate["state"] == "needs_candidate"
    assert needs_candidate["ready"] is False
    assert needs_activation["state"] == "needs_activation"
    assert needs_activation["messages"] == ["Activate candidate"]
