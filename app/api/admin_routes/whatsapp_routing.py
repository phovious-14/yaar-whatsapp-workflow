"""Admin endpoints for test-number routing and supplier promotion."""

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agentic.spec_templates import ProductTemplate
from app.api.admin_routes.shared import audit_admin, check_admin_auth
from app.core.config import settings
from app.core.database import get_session
from app.core.phone import PhoneNormalizationError, normalize_phone, phone_lookup_values
from app.models.supplier_promotion import SupplierPromotion
from app.models.user import Buyer, Supplier, User, UserRole
from app.models.inquiry import Inquiry
from app.models.outbox import OutboundMessageOutbox, OutboxStatus
from app.models.supplier_delivery import InquirySupplierRoute
from app.models.product_spec import ProductSchemaRelease
from app.models.whatsapp_routing_rule import WhatsAppRoutingRule
from app.services.fastener_catalog import FASTENER_PRODUCTS_BY_ID
from app.services.product_specifications import (
    get_template,
    schema_release_sha256,
    validate_schema,
)
from app.services.supplier_places import upsert_primary_supplier_place
from app.services.supplier_product_offerings import (
    normalize_capabilities,
    replace_supplier_offerings,
)
from app.services.supplier_capability_variants import (
    normalize_variant_attributes,
    validate_variant_attributes,
    replace_supplier_capability_variants,
)
from app.services.supplier_promotion import (
    SupplierPromotionUnavailable,
    acknowledge_staging_buyer_promotion,
    acknowledge_staging_supplier_promotion,
    load_staging_buyer_snapshot,
    load_staging_identity_directory,
    load_staging_rollback_snapshot,
    load_staging_supplier_snapshot,
    reactivate_staging_test_identity,
)
from app.services.inquiry_policy import TERMINAL_INQUIRY_STATUSES
from app.services.whatsapp_routing_registry import whatsapp_routing_registry


router = APIRouter()


class CreateWhatsAppRoutingRulePayload(BaseModel):
    country_code: str = Field(default="91", min_length=1, max_length=5)
    national_number: str = Field(min_length=6, max_length=20)
    label: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)
    expires_at: datetime | None = None
    confirm_staging_identity: bool = False


class BulkWhatsAppRoutingRulesPayload(BaseModel):
    country_code: str = Field(default="91", min_length=1, max_length=5)
    numbers: list[str] = Field(min_length=1, max_length=100)
    label: str | None = Field(default=None, max_length=120)
    expires_at: datetime | None = None
    confirm_staging_identity: bool = False


class UpdateWhatsAppRoutingRulePayload(BaseModel):
    label: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)
    enabled: bool | None = None
    expires_at: datetime | None = None
    clear_expiry: bool = False


class CheckWhatsAppRoutingPayload(BaseModel):
    country_code: str = Field(default="91", min_length=1, max_length=5)
    national_number: str = Field(min_length=6, max_length=20)


class ReleaseWhatsAppRoutingRulePayload(BaseModel):
    promotion_id: str
    confirm_profile_transfer: bool = False
    notes: str | None = Field(default=None, max_length=1000)


class ReleaseRequiredProductSchemasPayload(BaseModel):
    confirm_tested: bool = False
    notes: str | None = Field(default=None, max_length=1000)


class ReleaseBuyerRoutingRulePayload(BaseModel):
    source_revision: str = Field(min_length=64, max_length=64)
    confirm_profile_transfer: bool = False
    notes: str | None = Field(default=None, max_length=1000)


class ReleaseTestIdentityPayload(BaseModel):
    confirm_release: bool = False
    notes: str | None = Field(default=None, max_length=1000)


class RollbackTestRoutingRulePayload(BaseModel):
    source_revision: str = Field(min_length=64, max_length=64)
    confirm_rollback: bool = False
    expires_in_days: int = Field(default=30, ge=1, le=90)
    notes: str | None = Field(default=None, max_length=1000)


def _rollback_check(key: str, label: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"key": key, "label": label, "ok": ok, "detail": detail}


def _require_production_routing_environment() -> None:
    if settings.app_env != "production":
        raise HTTPException(
            status_code=409,
            detail="WhatsApp test routing is controlled by the production ingress",
        )


def _routing_phone_parts(country_code: str, national_number: str) -> tuple[str, str, str]:
    country_digits = "".join(character for character in country_code if character.isdigit())
    national_digits = "".join(character for character in national_number if character.isdigit())
    if national_digits.startswith("0"):
        national_digits = national_digits[1:]
    if not 1 <= len(country_digits) <= 4 or not 6 <= len(national_digits) <= 14:
        raise HTTPException(status_code=422, detail="Enter a valid country code and WhatsApp number")
    try:
        phone_e164 = normalize_phone(f"{country_digits}{national_digits}", country_digits)
    except PhoneNormalizationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return country_digits, national_digits, phone_e164


def _validated_expiry(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise HTTPException(status_code=422, detail="Expiry must include a timezone")
    normalized = value.astimezone(UTC)
    if normalized <= datetime.now(UTC):
        raise HTTPException(status_code=422, detail="Expiry must be in the future")
    return normalized


def _routing_rule_dict(rule: WhatsAppRoutingRule) -> dict:
    now = datetime.now(UTC)
    expired = bool(rule.expires_at and rule.expires_at <= now)
    released = bool(rule.released_at or rule.target_environment == "production")
    state = "production" if released else "staging" if rule.enabled and not expired else "quarantined"
    expires_soon = bool(
        rule.expires_at
        and not expired
        and rule.expires_at <= now + timedelta(days=3)
    )
    return {
        "id": rule.id,
        "country_code": rule.country_code,
        "national_number": rule.national_number,
        "phone_e164": rule.phone_e164,
        "target_environment": rule.target_environment,
        "label": rule.label,
        "notes": rule.notes,
        "enabled": rule.enabled,
        "expired": expired,
        "expires_soon": expires_soon,
        "effective": state == "staging" and rule.deleted_at is None,
        "routing_state": state,
        "expires_at": rule.expires_at.isoformat() if rule.expires_at else None,
        "released_at": rule.released_at.isoformat() if rule.released_at else None,
        "released_by": rule.released_by,
        "release_notes": rule.release_notes,
        "status_forward_until": (
            rule.status_forward_until.isoformat() if rule.status_forward_until else None
        ),
        "created_at": rule.created_at.isoformat() if rule.created_at else None,
        "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
    }


def _product_release_dict(
    offering: dict[str, Any],
    conflicts: list[dict[str, str]],
) -> dict[str, Any]:
    product_id = str(offering.get("catalog_product_id") or "")
    related = [
        item
        for item in conflicts
        if str(item.get("key") or "").endswith(f":{product_id}")
    ]
    categories = {str(item.get("key") or "").split(":", 1)[0] for item in related}
    if "production_candidate_activation" in categories:
        state = "needs_activation"
    elif categories & {"production_schema", "schema_drift"}:
        state = "needs_candidate"
    elif related:
        state = "invalid"
    else:
        state = "ready"
    return {
        "catalog_product_id": offering.get("catalog_product_id"),
        "product_key": offering.get("product_key"),
        "product_name": offering.get("product_name"),
        "schema_version": offering.get("schema_version"),
        "schema_release_sha256": offering.get("schema_release_sha256"),
        "state": state,
        "messages": [str(item.get("message") or "") for item in related],
        "ready": state == "ready",
    }


def _mark_routing_rule_released(
    rule: WhatsAppRoutingRule,
    *,
    now: datetime,
    notes: str | None,
) -> None:
    rule.target_environment = "production"
    rule.enabled = False
    rule.released_at = now
    rule.released_by = settings.admin_username
    rule.release_notes = notes.strip() if notes else None
    rule.status_forward_until = None
    rule.updated_by = settings.admin_username


def _mark_routing_rule_returned_to_staging(
    rule: WhatsAppRoutingRule,
    *,
    now: datetime,
    expires_in_days: int,
) -> None:
    rule.target_environment = "staging"
    rule.enabled = True
    rule.expires_at = now + timedelta(days=expires_in_days)
    rule.released_at = None
    rule.released_by = None
    rule.release_notes = None
    rule.status_forward_until = None
    rule.updated_by = settings.admin_username


async def _production_buyer_conflicts(
    session: AsyncSession,
    phone_e164: str,
) -> list[dict[str, str]]:
    user = (
        await session.execute(
            select(User).where(
                User.phone.in_(phone_lookup_values(phone_e164, settings.default_country_code))
            )
        )
    ).scalar_one_or_none()
    if not user:
        return []
    supplier = (
        await session.execute(select(Supplier).where(Supplier.user_id == user.id))
    ).scalar_one_or_none()
    conflicts: list[dict[str, str]] = []
    if user.role not in {UserRole.unknown, UserRole.buyer}:
        conflicts.append(
            {
                "key": "production_role",
                "message": f"Production phone already belongs to a {user.role} account",
            }
        )
    if supplier:
        conflicts.append(
            {
                "key": "production_supplier",
                "message": "Production phone already has a supplier profile",
            }
        )
    return conflicts


def _buyer_promotion_preview_dict(
    snapshot: dict[str, Any],
    conflicts: list[dict[str, str]],
) -> dict[str, Any]:
    profile = snapshot.get("profile") or {}
    buyer = profile.get("buyer") or {}
    user = profile.get("user") or {}
    return {
        "source_revision": snapshot.get("source_revision"),
        "ready": bool(snapshot.get("ready")) and not conflicts,
        "checks": snapshot.get("checks") or [],
        "conflicts": conflicts,
        "profile": {
            "phone_e164": profile.get("phone_e164"),
            "display_name": user.get("name"),
            "business_name": buyer.get("business_name"),
            "location": buyer.get("location"),
            "industry_type": buyer.get("industry_type"),
            "consent_recorded": bool(user.get("privacy_consent_at")),
        },
        "transfer_scope": [
            "Phone identity and buyer role",
            "Consent and preferred language",
            "Business, industry, and saved buyer location",
        ],
        "excluded_scope": [
            "Staging inquiries and quotes",
            "Message and workflow history",
            "Test notification tokens",
        ],
    }


async def _production_rollback_assessment(
    session: AsyncSession,
    rule: WhatsAppRoutingRule,
    staging_snapshot: dict[str, Any],
) -> dict[str, Any]:
    profile = staging_snapshot.get("profile") or {}
    identity_type = str(profile.get("identity_type") or "unregistered")
    source_identity_id = profile.get("source_identity_id")
    checks = list(staging_snapshot.get("checks") or [])
    user = (
        await session.execute(
            select(User).where(
                User.phone.in_(phone_lookup_values(rule.phone_e164, settings.default_country_code))
            )
        )
    ).scalar_one_or_none()
    buyer = None
    supplier = None
    mode = "route_only"
    if user:
        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
        supplier = (
            await session.execute(select(Supplier).where(Supplier.user_id == user.id))
        ).scalar_one_or_none()

    if identity_type == "supplier":
        mode = "promoted_supplier"
        transferred = bool(
            user
            and supplier
            and user.role in {UserRole.supplier, UserRole.both}
            and str((supplier.metadata_json or {}).get("source_staging_supplier_id") or "")
            == str(source_identity_id or "")
        )
        checks.append(
            _rollback_check(
                "production_supplier",
                "Production supplier matches the staging source",
                transferred,
                "The production supplier link changed; resolve it before rollback",
            )
        )
        active_work = 0
        if supplier:
            active_work = int(
                (
                    await session.execute(
                        select(func.count(InquirySupplierRoute.id))
                        .join(Inquiry, Inquiry.id == InquirySupplierRoute.inquiry_id)
                        .where(
                            InquirySupplierRoute.supplier_id == supplier.id,
                            Inquiry.status.not_in(TERMINAL_INQUIRY_STATUSES),
                        )
                    )
                ).scalar_one()
                or 0
            )
        checks.append(
            _rollback_check(
                "production_work",
                "No active production supplier work",
                active_work == 0,
                f"{active_work} active production request(s) still involve this supplier",
            )
        )
    elif identity_type == "buyer":
        mode = "promoted_buyer"
        transferred = bool(
            user
            and buyer
            and user.role == UserRole.buyer
            and str((buyer.metadata_json or {}).get("source_staging_buyer_id") or "")
            == str(source_identity_id or "")
        )
        checks.append(
            _rollback_check(
                "production_buyer",
                "Production buyer matches the staging source",
                transferred,
                "The production buyer link changed; resolve it before rollback",
            )
        )
        active_work = 0
        if buyer:
            active_work = int(
                (
                    await session.execute(
                        select(func.count(Inquiry.id)).where(
                            Inquiry.buyer_id == buyer.id,
                            Inquiry.status.not_in(TERMINAL_INQUIRY_STATUSES),
                        )
                    )
                ).scalar_one()
                or 0
            )
        checks.append(
            _rollback_check(
                "production_work",
                "No active production buyer requests",
                active_work == 0,
                f"{active_work} active production request(s) still belong to this buyer",
            )
        )

    if mode != "route_only":
        pending_outbox = int(
            (
                await session.execute(
                    select(func.count(OutboundMessageOutbox.id)).where(
                        OutboundMessageOutbox.to_phone.in_(
                            phone_lookup_values(rule.phone_e164, settings.default_country_code)
                        ),
                        OutboundMessageOutbox.status == OutboxStatus.pending,
                    )
                )
            ).scalar_one()
            or 0
        )
        checks.append(
            _rollback_check(
                "production_outbox",
                "No pending production messages",
                pending_outbox == 0,
                f"{pending_outbox} production message(s) are waiting to send",
            )
        )

    ready = bool(staging_snapshot.get("ready")) and all(check.get("ok") for check in checks)
    return {
        "source_revision": staging_snapshot.get("source_revision"),
        "ready": ready,
        "mode": mode,
        "checks": checks,
        "profile": profile,
        "consequences": (
            [
                "WhatsApp test traffic returns to staging for 30 days",
                "The promoted production supplier is paused, not deleted",
                "Production inquiries, quotes, and audit history are preserved",
            ]
            if mode == "promoted_supplier"
            else [
                "WhatsApp test traffic returns to staging for 30 days",
                "The promoted production buyer login is paused, not deleted",
                "Production inquiries, quotes, and audit history are preserved",
            ]
            if mode == "promoted_buyer"
            else [
                "WhatsApp test traffic returns to staging for 30 days",
                "No production user or profile data is changed",
                "A future production release remains explicit",
            ]
        ),
        "_user": user,
        "_buyer": buyer,
        "_supplier": supplier,
    }


def _rollback_preview_dict(assessment: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in assessment.items()
        if not key.startswith("_")
    }


def _promotion_preview_dict(promotion: SupplierPromotion) -> dict[str, Any]:
    profile = promotion.snapshot_json or {}
    supplier = profile.get("supplier") or {}
    place = profile.get("place") or {}
    offerings = profile.get("offerings") or []
    readiness = promotion.readiness_json or {}
    conflicts = promotion.conflicts_json or []
    conflict_keys = {str(item.get("key") or "") for item in conflicts}
    return {
        "promotion_id": promotion.id,
        "status": promotion.status,
        "source_revision": promotion.source_revision,
        "ready": bool(readiness.get("source_ready")) and not conflicts,
        "checks": readiness.get("checks") or [],
        "conflicts": conflicts,
        "warnings": readiness.get("warnings") or [],
        "profile": {
            "shop_name": supplier.get("shop_name"),
            "phone_e164": promotion.phone_e164,
            "location": place.get("formatted_address") or supplier.get("location"),
            "maps_url": place.get("maps_url"),
            "service_radius_km": place.get("service_radius_km"),
            "product_count": len(offerings),
            "capability_count": sum(
                len(offering.get("variants") or [])
                or len((offering.get("capabilities") or {}).keys())
                for offering in offerings
            ),
            "products": [offering.get("product_name") for offering in offerings],
            "product_releases": [
                _product_release_dict(offering, conflicts)
                for offering in offerings
            ],
        },
        "schema_actions": {
            "needs_candidate": any(
                key.startswith("production_schema:") or key.startswith("schema_drift:")
                for key in conflict_keys
            ),
            "needs_activation": any(
                key.startswith("production_candidate_activation:")
                for key in conflict_keys
            ),
        },
    }


def _deduplicate_issues(items: list[dict[str, str]]) -> list[dict[str, str]]:
    return list(
        {
            (item["key"], item["message"]): item
            for item in items
        }.values()
    )


def _source_template(offering: dict[str, Any]) -> ProductTemplate | None:
    template = ProductTemplate.from_snapshot(offering.get("schema_snapshot"))
    if not template or template.product_key != offering.get("product_key"):
        return None
    try:
        validate_schema([field.model_dump(mode="json") for field in template.fields])
    except ValueError:
        return None
    return template


def _schema_release_payloads_from_profile(
    profile: dict[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    from app.services.product_schema_releases import build_schema_release_payload

    payloads_by_product_key: dict[str, dict[str, Any]] = {}
    errors: list[dict[str, str]] = []
    for offering in profile.get("offerings") or []:
        product_id = str(offering.get("catalog_product_id") or "")
        definition = FASTENER_PRODUCTS_BY_ID.get(product_id)
        if not definition or definition.get("specification_key") != offering.get("product_key"):
            errors.append(
                {
                    "key": f"catalog:{product_id or 'missing'}",
                    "message": f"Catalog product {product_id or 'unknown'} is unavailable",
                }
            )
            continue
        source_template = _source_template(offering)
        if not source_template:
            errors.append(
                {
                    "key": f"source_schema:{product_id}",
                    "message": (
                        f"{definition['name']} was not configured against a valid published "
                        "staging schema"
                    ),
                }
            )
            continue
        source_sha256 = schema_release_sha256(source_template)
        declared_sha256 = str(offering.get("schema_release_sha256") or "")
        if declared_sha256 != source_sha256:
            errors.append(
                {
                    "key": f"source_schema_checksum:{product_id}",
                    "message": f"Re-save {definition['name']} in staging before release",
                }
            )
            continue
        payload = build_schema_release_payload(source_template)
        existing = payloads_by_product_key.get(source_template.product_key)
        if existing and existing["source_schema_sha256"] != payload["source_schema_sha256"]:
            errors.append(
                {
                    "key": f"source_schema_conflict:{source_template.product_key}",
                    "message": (
                        f"{definition['name']} uses a different staged schema than another "
                        "selected product in the same specification family"
                    ),
                }
            )
            continue
        payloads_by_product_key[source_template.product_key] = payload
    return list(payloads_by_product_key.values()), _deduplicate_issues(errors)


async def _production_promotion_assessment(
    session: AsyncSession,
    profile: dict[str, Any],
) -> dict[str, list[dict[str, str]]]:
    conflicts: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    phone_e164 = str(profile.get("phone_e164") or "")
    source_supplier_id = str(profile.get("source_supplier_id") or "")
    user = (
        await session.execute(
            select(User).where(
                User.phone.in_(phone_lookup_values(phone_e164, settings.default_country_code))
            )
        )
    ).scalar_one_or_none()
    supplier = None
    if user:
        if user.role not in {UserRole.unknown, UserRole.supplier}:
            conflicts.append(
                {
                    "key": "phone_role",
                    "message": "This production number belongs to a non-supplier account",
                }
            )
        supplier = (
            await session.execute(select(Supplier).where(Supplier.user_id == user.id))
        ).scalar_one_or_none()
    if supplier and supplier.is_active:
        existing_source = (supplier.metadata_json or {}).get("source_staging_supplier_id")
        if existing_source != source_supplier_id:
            conflicts.append(
                {
                    "key": "active_supplier",
                    "message": "An unrelated active production supplier already uses this number",
                }
            )

    gstin = ((profile.get("supplier") or {}).get("metadata") or {}).get("gstin")
    if gstin:
        statement = select(Supplier).where(Supplier.metadata_json["gstin"].astext == str(gstin))
        if supplier:
            statement = statement.where(Supplier.id != supplier.id)
        duplicate = (await session.execute(statement)).scalars().first()
        if duplicate:
            conflicts.append(
                {
                    "key": "gstin",
                    "message": "Another production supplier already uses this GSTIN",
                }
            )

    for offering in profile.get("offerings") or []:
        product_id = str(offering.get("catalog_product_id") or "")
        definition = FASTENER_PRODUCTS_BY_ID.get(product_id)
        if not definition or definition.get("specification_key") != offering.get("product_key"):
            conflicts.append(
                {
                    "key": f"catalog:{product_id or 'missing'}",
                    "message": f"Catalog product {product_id or 'unknown'} is unavailable in production",
                }
            )
            continue
        template = await get_template(session, str(offering.get("product_key") or ""))
        source_template = _source_template(offering)
        if not source_template:
            conflicts.append(
                {
                    "key": f"source_schema:{product_id}",
                    "message": (
                        f"{definition['name']} was not configured against a valid published "
                        "staging schema"
                    ),
                }
            )
            continue
        source_sha256 = schema_release_sha256(source_template)
        schema_candidate = (
            await session.execute(
                select(ProductSchemaRelease).where(
                    ProductSchemaRelease.source_environment == "staging",
                    ProductSchemaRelease.product_key == str(offering.get("product_key") or ""),
                    ProductSchemaRelease.source_schema_sha256 == source_sha256,
                )
            )
        ).scalar_one_or_none()
        declared_sha256 = str(offering.get("schema_release_sha256") or "")
        if not declared_sha256 or declared_sha256 != source_sha256:
            conflicts.append(
                {
                    "key": f"source_schema_checksum:{product_id}",
                    "message": f"Re-save {definition['name']} in staging before release",
                }
            )
            continue
        if not template:
            if schema_candidate and schema_candidate.status == "candidate":
                conflicts.append(
                    {
                        "key": f"production_candidate_activation:{product_id}",
                        "message": (
                            f"Activate the {definition['name']} production candidate "
                            f"({source_sha256[:12]}) before releasing this supplier."
                        ),
                    }
                )
                continue
            conflicts.append(
                {
                    "key": f"production_schema:{product_id}",
                    "message": (
                        f"Create the production candidate for {definition['name']} before "
                        "activating this supplier"
                    ),
                }
            )
            continue
        production_sha256 = schema_release_sha256(template)
        if production_sha256 != source_sha256:
            if schema_candidate and schema_candidate.status == "candidate":
                conflicts.append(
                    {
                        "key": f"production_candidate_activation:{product_id}",
                        "message": (
                            f"Activate the {definition['name']} production candidate "
                            f"({source_sha256[:12]}) before releasing this supplier."
                        ),
                    }
                )
                continue
            conflicts.append(
                {
                    "key": f"schema_drift:{product_id}",
                    "message": (
                        f"Production has a different {definition['name']} schema. Push staging "
                        f"schema {source_sha256[:12]} first."
                    ),
                }
            )
            continue
        allowed_fields = {
            field.key
            for field in template.fields
            if field.is_active and field.key != "quantity"
        }
        try:
            variants = offering.get("variants") or []
            if variants:
                for variant in variants:
                    attributes = normalize_variant_attributes(
                        variant.get("attributes") or {},
                        allowed_fields,
                    )
                    validate_variant_attributes(attributes, template)
            else:
                normalize_capabilities(
                    offering.get("capabilities") or {},
                    allowed_fields,
                )
        except ValueError as exc:
            conflicts.append(
                {
                    "key": f"capabilities:{product_id}",
                    "message": str(exc),
                }
            )
            continue
    return {
        "conflicts": _deduplicate_issues(conflicts),
        "warnings": _deduplicate_issues(warnings),
    }


async def _production_promotion_conflicts(
    session: AsyncSession,
    profile: dict[str, Any],
) -> list[dict[str, str]]:
    """Compatibility wrapper used by confirm-time guards and older tests."""
    return (await _production_promotion_assessment(session, profile))["conflicts"]


def _parsed_optional_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


async def _upsert_whatsapp_routing_rule(
    session: AsyncSession,
    *,
    country_code: str,
    national_number: str,
    label: str | None,
    notes: str | None,
    expires_at: datetime | None,
) -> tuple[WhatsAppRoutingRule, bool]:
    country_code, national_number, phone_e164 = _routing_phone_parts(country_code, national_number)
    expiry = _validated_expiry(expires_at)
    production_user = (
        await session.execute(
            select(User).where(
                User.phone.in_(phone_lookup_values(phone_e164, settings.default_country_code))
            )
        )
    ).scalar_one_or_none()
    if production_user:
        raise HTTPException(
            status_code=409,
            detail=(
                "This number already has a production identity. Resolve or use a dedicated "
                "test number before routing it to staging."
            ),
        )
    rule = (
        await session.execute(
            select(WhatsAppRoutingRule).where(WhatsAppRoutingRule.phone_e164 == phone_e164)
        )
    ).scalar_one_or_none()
    created = rule is None
    if rule is None:
        rule = WhatsAppRoutingRule(
            country_code=country_code,
            national_number=national_number,
            phone_e164=phone_e164,
            target_environment="staging",
            label=label.strip() if label else None,
            notes=notes.strip() if notes else None,
            enabled=True,
            expires_at=expiry,
            created_by=settings.admin_username,
            updated_by=settings.admin_username,
        )
        session.add(rule)
    else:
        rule.country_code = country_code
        rule.national_number = national_number
        rule.target_environment = "staging"
        rule.label = label.strip() if label else rule.label
        rule.notes = notes.strip() if notes else rule.notes
        rule.enabled = True
        rule.expires_at = expiry
        rule.released_at = None
        rule.released_by = None
        rule.release_notes = None
        rule.status_forward_until = None
        rule.deleted_at = None
        rule.updated_by = settings.admin_username
    await session.flush()
    audit_admin(
        session,
        "whatsapp_routing_rule_created" if created else "whatsapp_routing_rule_reactivated",
        "whatsapp_routing_rule",
        rule.id,
        {"phone_e164": phone_e164, "target_environment": "staging"},
    )
    return rule, created


@router.get("/admin/api/settings/whatsapp-routing")
async def get_whatsapp_routing_rules(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    rules = (
        await session.execute(
            select(WhatsAppRoutingRule)
            .where(WhatsAppRoutingRule.deleted_at.is_(None))
            .order_by(WhatsAppRoutingRule.enabled.desc(), WhatsAppRoutingRule.updated_at.desc())
        )
    ).scalars().all()
    pending_cleanup_rule_ids = set(
        (
            await session.execute(
                select(SupplierPromotion.routing_rule_id).where(
                    SupplierPromotion.status == "cleanup_pending"
                )
            )
        ).scalars()
    )
    identity_directory_available = True
    try:
        identities = await load_staging_identity_directory(
            [rule.phone_e164 for rule in rules]
        )
    except SupplierPromotionUnavailable:
        identities = {}
        identity_directory_available = False
    items = [
        {
            **_routing_rule_dict(rule),
            "staging_cleanup_pending": rule.id in pending_cleanup_rule_ids,
            "staging_identity": identities.get(rule.phone_e164) or {
                "type": "unavailable" if not identity_directory_available else "unregistered",
                "user_id": None,
                "user_role": None,
                "user_active": None,
                "display_name": None,
                "buyer_id": None,
                "supplier_id": None,
                "supplier_shop_name": None,
                "supplier_active": None,
                "can_preview_supplier_release": False,
                "supplier_release_block_reason": (
                    "Staging identity lookup is temporarily unavailable"
                    if not identity_directory_available
                    else "No staging supplier profile is onboarded for this test number"
                ),
                "can_preview_buyer_release": False,
                "buyer_release_block_reason": (
                    "Staging identity lookup is temporarily unavailable"
                    if not identity_directory_available
                    else "No active buyer-only profile is available for this test number"
                ),
                "can_release_test_identity": identity_directory_available,
            },
        }
        for rule in rules
    ]
    return {
        "source_environment": "production",
        "target_environment": "staging",
        "staging_webhook_configured": bool(settings.staging_webhook_url),
        "identity_directory_available": identity_directory_available,
        "cache_ttl_seconds": whatsapp_routing_registry.ttl_seconds,
        "active_count": sum(1 for item in items if item["effective"]),
        "quarantined_count": sum(1 for item in items if item["routing_state"] == "quarantined"),
        "expiring_soon_count": sum(1 for item in items if item["expires_soon"]),
        "items": items,
    }


@router.post("/admin/api/settings/whatsapp-routing/numbers", status_code=201)
async def create_whatsapp_routing_rule(
    data: CreateWhatsAppRoutingRulePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    if not data.confirm_staging_identity:
        raise HTTPException(
            status_code=422,
            detail="Confirm that these numbers belong to approved staging test identities",
        )
    rule, created = await _upsert_whatsapp_routing_rule(
        session,
        country_code=data.country_code,
        national_number=data.national_number,
        label=data.label,
        notes=data.notes,
        expires_at=data.expires_at,
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {"status": "created" if created else "reactivated", "rule": _routing_rule_dict(rule)}


@router.post("/admin/api/settings/whatsapp-routing/bulk", status_code=201)
async def bulk_create_whatsapp_routing_rules(
    data: BulkWhatsAppRoutingRulesPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    if not data.confirm_staging_identity:
        raise HTTPException(
            status_code=422,
            detail="Confirm that these numbers belong to approved staging test identities",
        )
    results: list[dict] = []
    seen: set[str] = set()
    for raw_number in data.numbers:
        country_code, national_number, phone_e164 = _routing_phone_parts(data.country_code, raw_number)
        if phone_e164 in seen:
            continue
        seen.add(phone_e164)
        rule, created = await _upsert_whatsapp_routing_rule(
            session,
            country_code=country_code,
            national_number=national_number,
            label=data.label,
            notes=None,
            expires_at=data.expires_at,
        )
        results.append({"status": "created" if created else "reactivated", "rule": _routing_rule_dict(rule)})
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {"count": len(results), "items": results}


@router.patch("/admin/api/settings/whatsapp-routing/numbers/{rule_id}")
async def update_whatsapp_routing_rule(
    rule_id: str,
    data: UpdateWhatsAppRoutingRulePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        raise HTTPException(status_code=409, detail="A released production route cannot be edited")
    before = _routing_rule_dict(rule)
    fields = data.model_fields_set
    if "label" in fields:
        rule.label = data.label.strip() if data.label else None
    if "notes" in fields:
        rule.notes = data.notes.strip() if data.notes else None
    if data.enabled is not None:
        rule.enabled = data.enabled
    if data.clear_expiry:
        rule.expires_at = None
    elif "expires_at" in fields:
        rule.expires_at = _validated_expiry(data.expires_at)
    rule.updated_by = settings.admin_username
    audit_admin(
        session,
        "whatsapp_routing_rule_updated",
        "whatsapp_routing_rule",
        rule.id,
        {"before": before, "after": _routing_rule_dict(rule)},
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {"status": "success", "rule": _routing_rule_dict(rule)}


@router.delete("/admin/api/settings/whatsapp-routing/numbers/{rule_id}")
async def delete_whatsapp_routing_rule(
    rule_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        raise HTTPException(status_code=409, detail="A released production route cannot be quarantined")
    rule.enabled = False
    rule.updated_by = settings.admin_username
    audit_admin(
        session,
        "whatsapp_routing_rule_quarantined",
        "whatsapp_routing_rule",
        rule.id,
        {"phone_e164": rule.phone_e164},
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {"status": "quarantined", "id": rule.id}


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/release/buyer/preview")
async def preview_whatsapp_buyer_release(
    rule_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        raise HTTPException(status_code=409, detail="This identity is already in production")
    try:
        snapshot = await load_staging_buyer_snapshot(rule.phone_e164)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SupplierPromotionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    conflicts = await _production_buyer_conflicts(session, rule.phone_e164)
    return _buyer_promotion_preview_dict(snapshot, conflicts)


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/release/buyer/confirm")
async def release_whatsapp_buyer(
    rule_id: str,
    data: ReleaseBuyerRoutingRulePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    if not data.confirm_profile_transfer:
        raise HTTPException(status_code=422, detail="Confirm the buyer profile transfer")
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        return {"status": "already_released", "rule": _routing_rule_dict(rule)}

    try:
        snapshot = await load_staging_buyer_snapshot(rule.phone_e164)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SupplierPromotionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if snapshot.get("source_revision") != data.source_revision or not snapshot.get("ready"):
        raise HTTPException(
            status_code=409,
            detail="The staging buyer changed or has active work. Preview the release again.",
        )
    conflicts = await _production_buyer_conflicts(session, rule.phone_e164)
    if conflicts:
        raise HTTPException(status_code=409, detail=conflicts[0]["message"])

    profile = snapshot.get("profile") or {}
    user_data = profile.get("user") or {}
    buyer_data = profile.get("buyer") or {}
    user = (
        await session.execute(
            select(User).where(
                User.phone.in_(phone_lookup_values(rule.phone_e164, settings.default_country_code))
            )
        )
    ).scalar_one_or_none()
    if not user:
        user = User(phone=rule.phone_e164, role=UserRole.buyer)
        session.add(user)
    user.phone = rule.phone_e164
    user.name = user.name or user_data.get("name")
    user.language = user.language or user_data.get("language") or settings.default_buyer_language
    user.role = UserRole.buyer
    user.is_active = True
    user.privacy_consent_at = user.privacy_consent_at or _parsed_optional_datetime(
        user_data.get("privacy_consent_at")
    )
    user.privacy_policy_version = (
        user.privacy_policy_version or user_data.get("privacy_policy_version")
    )
    user.privacy_consent_source = (
        user.privacy_consent_source or user_data.get("privacy_consent_source")
    )
    await session.flush()

    buyer = (
        await session.execute(select(Buyer).where(Buyer.user_id == user.id))
    ).scalar_one_or_none()
    if not buyer:
        buyer = Buyer(user_id=user.id, metadata_json={})
        session.add(buyer)
    buyer.business_name = buyer.business_name or buyer_data.get("business_name")
    buyer.location = buyer.location or buyer_data.get("location")
    buyer.industry_type = buyer.industry_type or buyer_data.get("industry_type")
    now = datetime.now(UTC)
    buyer.metadata_json = {
        **(buyer.metadata_json or {}),
        "onboarding_source": "staging_promotion",
        "source_staging_user_id": profile.get("source_user_id"),
        "source_staging_buyer_id": profile.get("source_buyer_id"),
        "source_revision": snapshot.get("source_revision"),
        "promoted_from_staging_at": now.isoformat(),
    }
    await session.flush()

    before = _routing_rule_dict(rule)
    _mark_routing_rule_released(rule, now=now, notes=data.notes)
    audit_admin(
        session,
        "whatsapp_buyer_released_to_production",
        "whatsapp_routing_rule",
        rule.id,
        {
            "before": before,
            "after": _routing_rule_dict(rule),
            "buyer_id": buyer.id,
            "source_buyer_id": profile.get("source_buyer_id"),
            "source_revision": snapshot.get("source_revision"),
        },
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    staging_acknowledged = await acknowledge_staging_buyer_promotion(
        str(profile.get("source_buyer_id") or ""),
        buyer.id,
    )
    return {
        "status": "released",
        "rule": _routing_rule_dict(rule),
        "buyer_id": buyer.id,
        "staging_acknowledged": staging_acknowledged,
    }


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/release/identity")
async def release_whatsapp_test_identity(
    rule_id: str,
    data: ReleaseTestIdentityPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    if not data.confirm_release:
        raise HTTPException(status_code=422, detail="Confirm ending the staging test route")
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        return {"status": "already_released", "rule": _routing_rule_dict(rule)}
    try:
        identity = (await load_staging_identity_directory([rule.phone_e164])).get(rule.phone_e164)
    except SupplierPromotionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not identity or identity.get("type") not in {"registered", "unregistered"}:
        raise HTTPException(
            status_code=409,
            detail="Use the buyer or supplier promotion action for this staging identity",
        )
    now = datetime.now(UTC)
    before = _routing_rule_dict(rule)
    _mark_routing_rule_released(rule, now=now, notes=data.notes)
    audit_admin(
        session,
        "whatsapp_test_identity_released_to_production",
        "whatsapp_routing_rule",
        rule.id,
        {
            "before": before,
            "after": _routing_rule_dict(rule),
            "staging_identity_type": identity.get("type"),
        },
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {"status": "released", "rule": _routing_rule_dict(rule)}


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/rollback/preview")
async def preview_whatsapp_test_rollback(
    rule_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.target_environment != "production" or not rule.released_at:
        raise HTTPException(status_code=409, detail="Only a released production test route can be rolled back")
    try:
        staging_snapshot = await load_staging_rollback_snapshot(rule.phone_e164)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SupplierPromotionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    assessment = await _production_rollback_assessment(session, rule, staging_snapshot)
    return _rollback_preview_dict(assessment)


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/rollback/confirm")
async def rollback_whatsapp_test_to_staging(
    rule_id: str,
    data: RollbackTestRoutingRulePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    if not data.confirm_rollback:
        raise HTTPException(status_code=422, detail="Confirm returning this test identity to staging")
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.target_environment != "production" or not rule.released_at:
        return {"status": "already_in_staging", "rule": _routing_rule_dict(rule)}

    try:
        staging_snapshot = await load_staging_rollback_snapshot(rule.phone_e164)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SupplierPromotionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if staging_snapshot.get("source_revision") != data.source_revision:
        raise HTTPException(status_code=409, detail="The staging identity changed. Preview rollback again")
    assessment = await _production_rollback_assessment(session, rule, staging_snapshot)
    if not assessment["ready"]:
        failed = next(
            (check for check in assessment["checks"] if not check.get("ok")),
            None,
        )
        raise HTTPException(
            status_code=409,
            detail=(failed or {}).get("detail") or "Rollback checks did not pass",
        )

    profile = assessment["profile"]
    staging_restored = await reactivate_staging_test_identity(
        rule.phone_e164,
        expected_identity_type=profile["identity_type"],
        expected_source_identity_id=profile.get("source_identity_id"),
    )
    if not staging_restored:
        raise HTTPException(
            status_code=503,
            detail="Staging could not reactivate this identity. Production remains unchanged",
        )

    now = datetime.now(UTC)
    mode = assessment["mode"]
    user = assessment.get("_user")
    buyer = assessment.get("_buyer")
    supplier = assessment.get("_supplier")
    if mode == "promoted_supplier" and supplier and user:
        supplier.is_active = False
        user.is_active = False
        supplier.metadata_json = {
            **(supplier.metadata_json or {}),
            "promotion_status": "rolled_back_to_staging",
            "rolled_back_to_staging_at": now.isoformat(),
        }
        promotion = (
            await session.execute(
                select(SupplierPromotion)
                .where(SupplierPromotion.routing_rule_id == rule.id)
                .order_by(SupplierPromotion.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if promotion:
            promotion.status = "rolled_back"
            promotion.last_error = None
    elif mode == "promoted_buyer" and buyer and user:
        user.is_active = False
        buyer.metadata_json = {
            **(buyer.metadata_json or {}),
            "promotion_status": "rolled_back_to_staging",
            "rolled_back_to_staging_at": now.isoformat(),
        }

    before = _routing_rule_dict(rule)
    previous_release = {
        "released_at": rule.released_at.isoformat() if rule.released_at else None,
        "released_by": rule.released_by,
        "release_notes": rule.release_notes,
    }
    _mark_routing_rule_returned_to_staging(
        rule,
        now=now,
        expires_in_days=data.expires_in_days,
    )
    audit_admin(
        session,
        "whatsapp_test_identity_rolled_back_to_staging",
        "whatsapp_routing_rule",
        rule.id,
        {
            "before": before,
            "after": _routing_rule_dict(rule),
            "mode": mode,
            "source_revision": data.source_revision,
            "previous_release": previous_release,
            "notes": data.notes.strip() if data.notes else None,
        },
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {
        "status": "rolled_back",
        "mode": mode,
        "rule": _routing_rule_dict(rule),
    }


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/release/preview")
async def preview_whatsapp_routing_rule_release(
    rule_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        raise HTTPException(status_code=409, detail="This supplier is already in production")

    try:
        snapshot = await load_staging_supplier_snapshot(rule.phone_e164)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SupplierPromotionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    profile = snapshot.get("profile") or {}
    assessment = await _production_promotion_assessment(session, profile)
    conflicts = assessment["conflicts"]
    if profile.get("phone_e164") != rule.phone_e164:
        conflicts.append(
            {
                "key": "phone_mismatch",
                "message": "The staging supplier phone does not match this routing number",
            }
        )
    source_revision = str(snapshot.get("source_revision") or "")
    if not source_revision:
        raise HTTPException(status_code=502, detail="Staging returned an invalid supplier snapshot")

    promotion = (
        await session.execute(
            select(SupplierPromotion).where(
                SupplierPromotion.routing_rule_id == rule.id,
                SupplierPromotion.source_revision == source_revision,
            )
        )
    ).scalar_one_or_none()
    if not promotion:
        promotion = SupplierPromotion(
            routing_rule_id=rule.id,
            phone_e164=rule.phone_e164,
            source_supplier_id=str(profile.get("source_supplier_id") or ""),
            source_revision=source_revision,
            created_by=settings.admin_username,
        )
        session.add(promotion)
    if promotion.status != "completed":
        promotion.status = "ready" if snapshot.get("ready") and not conflicts else "blocked"
        promotion.snapshot_json = profile
        promotion.readiness_json = {
            "source_ready": bool(snapshot.get("ready")),
            "checks": snapshot.get("checks") or [],
            "generated_at": snapshot.get("generated_at"),
            "warnings": assessment["warnings"],
        }
        promotion.conflicts_json = conflicts
        promotion.last_error = None
    await session.flush()
    audit_admin(
        session,
        "supplier_promotion_previewed",
        "supplier_promotion",
        promotion.id,
        {
            "routing_rule_id": rule.id,
            "source_revision": source_revision,
            "ready": promotion.status == "ready",
        },
    )
    await session.commit()
    return _promotion_preview_dict(promotion)


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/release/schemas")
async def push_whatsapp_routing_rule_release_schemas(
    rule_id: str,
    data: ReleaseRequiredProductSchemasPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_schema_releases import apply_production_schema_release

    _require_production_routing_environment()
    if not data.confirm_tested:
        raise HTTPException(
            status_code=422,
            detail="Confirm this supplier's staged mobile and WhatsApp tests before pushing schemas",
        )
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        raise HTTPException(status_code=409, detail="This supplier is already in production")

    try:
        snapshot = await load_staging_supplier_snapshot(rule.phone_e164)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SupplierPromotionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    profile = snapshot.get("profile") or {}
    if profile.get("phone_e164") != rule.phone_e164:
        raise HTTPException(
            status_code=409,
            detail="The staging supplier phone does not match this routing number",
        )
    payloads, payload_errors = _schema_release_payloads_from_profile(profile)
    if payload_errors:
        raise HTTPException(status_code=409, detail=payload_errors[0]["message"])
    if not payloads:
        raise HTTPException(status_code=409, detail="No staged supplier product schemas were found")

    releases: list[dict[str, Any]] = []
    for payload in payloads:
        try:
            release, assessment = await apply_production_schema_release(
                session,
                payload,
                released_by=settings.admin_username,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        releases.append(
            {
                "release_id": release.id,
                "product_key": release.product_key,
                "product_name": assessment["product_name"],
                "source_version": release.source_version,
                "production_version": release.production_version,
                "source_schema_sha256": release.source_schema_sha256,
                "status": "already_activated" if release.status == "activated" else "candidate",
            }
        )

    assessment = await _production_promotion_assessment(session, profile)
    source_revision = str(snapshot.get("source_revision") or "")
    promotion = None
    if source_revision:
        promotion = (
            await session.execute(
                select(SupplierPromotion).where(
                    SupplierPromotion.routing_rule_id == rule.id,
                    SupplierPromotion.source_revision == source_revision,
                )
            )
        ).scalar_one_or_none()
        if promotion and promotion.status != "completed":
            promotion.snapshot_json = profile
            promotion.status = (
                "ready"
                if snapshot.get("ready") and not assessment["conflicts"]
                else "blocked"
            )
            promotion.conflicts_json = assessment["conflicts"]
            readiness = promotion.readiness_json or {}
            readiness["warnings"] = assessment["warnings"]
            promotion.readiness_json = readiness

    audit_admin(
        session,
        "supplier_release_schemas_pushed",
        "whatsapp_routing_rule",
        rule.id,
        {
            "phone_e164": rule.phone_e164,
            "release_count": len(releases),
            "source_revision": source_revision,
            "notes": data.notes,
        },
    )
    await session.commit()
    return {
        "status": "success",
        "release_count": len(releases),
        "releases": releases,
        "remaining_conflicts": assessment["conflicts"],
        "promotion": _promotion_preview_dict(promotion) if promotion else None,
    }


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/release/schemas/activate")
async def activate_whatsapp_routing_rule_release_schemas(
    rule_id: str,
    data: ReleaseRequiredProductSchemasPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_schema_releases import activate_production_schema_release

    _require_production_routing_environment()
    if not data.confirm_tested:
        raise HTTPException(
            status_code=422,
            detail="Confirm this supplier's staged mobile and WhatsApp tests before activating schemas",
        )
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        raise HTTPException(status_code=409, detail="This supplier is already in production")

    try:
        snapshot = await load_staging_supplier_snapshot(rule.phone_e164)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SupplierPromotionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    profile = snapshot.get("profile") or {}
    if profile.get("phone_e164") != rule.phone_e164:
        raise HTTPException(
            status_code=409,
            detail="The staging supplier phone does not match this routing number",
        )
    payloads, payload_errors = _schema_release_payloads_from_profile(profile)
    if payload_errors:
        raise HTTPException(status_code=409, detail=payload_errors[0]["message"])
    if not payloads:
        raise HTTPException(status_code=409, detail="No staged supplier product schemas were found")

    releases: list[dict[str, Any]] = []
    for payload in payloads:
        try:
            release, assessment = await activate_production_schema_release(
                session,
                payload,
                activated_by=settings.admin_username,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        releases.append(
            {
                "release_id": release.id,
                "product_key": release.product_key,
                "product_name": assessment["product_name"],
                "source_version": release.source_version,
                "production_version": release.production_version,
                "source_schema_sha256": release.source_schema_sha256,
                "status": "activated",
            }
        )

    assessment = await _production_promotion_assessment(session, profile)
    source_revision = str(snapshot.get("source_revision") or "")
    promotion = None
    if source_revision:
        promotion = (
            await session.execute(
                select(SupplierPromotion).where(
                    SupplierPromotion.routing_rule_id == rule.id,
                    SupplierPromotion.source_revision == source_revision,
                )
            )
        ).scalar_one_or_none()
        if promotion and promotion.status != "completed":
            promotion.snapshot_json = profile
            promotion.status = (
                "ready"
                if snapshot.get("ready") and not assessment["conflicts"]
                else "blocked"
            )
            promotion.conflicts_json = assessment["conflicts"]
            readiness = promotion.readiness_json or {}
            readiness["warnings"] = assessment["warnings"]
            promotion.readiness_json = readiness

    audit_admin(
        session,
        "supplier_release_schemas_activated",
        "whatsapp_routing_rule",
        rule.id,
        {
            "phone_e164": rule.phone_e164,
            "release_count": len(releases),
            "source_revision": source_revision,
            "notes": data.notes,
        },
    )
    await session.commit()
    return {
        "status": "success",
        "release_count": len(releases),
        "releases": releases,
        "remaining_conflicts": assessment["conflicts"],
        "promotion": _promotion_preview_dict(promotion) if promotion else None,
    }


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/release/confirm")
async def release_whatsapp_routing_rule(
    rule_id: str,
    data: ReleaseWhatsAppRoutingRulePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    if not data.confirm_profile_transfer:
        raise HTTPException(status_code=422, detail="Confirm the supplier profile transfer")
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        return {"status": "already_released", "rule": _routing_rule_dict(rule)}

    promotion = await session.get(SupplierPromotion, data.promotion_id)
    if not promotion or promotion.routing_rule_id != rule.id:
        raise HTTPException(status_code=404, detail="Promotion preview not found")
    if promotion.status == "completed":
        return {
            "status": "already_released",
            "rule": _routing_rule_dict(rule),
            "promotion_id": promotion.id,
        }
    if promotion.status != "ready" or promotion.conflicts_json:
        raise HTTPException(status_code=409, detail="Resolve promotion blockers and preview again")

    try:
        current_snapshot = await load_staging_supplier_snapshot(rule.phone_e164)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SupplierPromotionUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if (
        current_snapshot.get("source_revision") != promotion.source_revision
        or not current_snapshot.get("ready")
    ):
        raise HTTPException(
            status_code=409,
            detail="The staging supplier changed or has new work. Preview the release again.",
        )

    profile = promotion.snapshot_json or {}
    conflicts = await _production_promotion_conflicts(session, profile)
    if conflicts:
        promotion.status = "blocked"
        promotion.conflicts_json = conflicts
        await session.commit()
        raise HTTPException(status_code=409, detail="Production conflicts changed. Preview again.")

    required_schema_releases = {
        str(offering.get("catalog_product_id") or ""): str(
            offering.get("schema_release_sha256") or ""
        )
        for offering in profile.get("offerings") or []
    }

    user_data = profile.get("user") or {}
    supplier_data = profile.get("supplier") or {}
    user = (
        await session.execute(
            select(User).where(
                User.phone.in_(phone_lookup_values(rule.phone_e164, settings.default_country_code))
            )
        )
    ).scalar_one_or_none()
    if user and user.role not in {UserRole.unknown, UserRole.supplier}:
        raise HTTPException(status_code=409, detail="Production phone belongs to another account role")
    if not user:
        user = User(phone=rule.phone_e164, role=UserRole.supplier)
        session.add(user)
    user.phone = rule.phone_e164
    user.name = user_data.get("name")
    user.language = user_data.get("language") or settings.default_buyer_language
    user.role = UserRole.supplier
    user.is_active = True
    user.privacy_consent_at = _parsed_optional_datetime(user_data.get("privacy_consent_at"))
    user.privacy_policy_version = user_data.get("privacy_policy_version")
    user.privacy_consent_source = user_data.get("privacy_consent_source")
    await session.flush()

    supplier = (
        await session.execute(select(Supplier).where(Supplier.user_id == user.id))
    ).scalar_one_or_none()
    if not supplier:
        supplier = Supplier(
            user_id=user.id,
            shop_name=str(supplier_data.get("shop_name") or "Supplier"),
        )
        session.add(supplier)
    supplier.shop_name = str(supplier_data.get("shop_name") or supplier.shop_name)
    supplier.location = supplier_data.get("location")
    supplier.categories = list(supplier_data.get("categories") or [])
    supplier.products = list(supplier_data.get("products") or [])
    supplier.materials = list(supplier_data.get("materials") or [])
    supplier.minimum_order_qty = supplier_data.get("minimum_order_qty")
    supplier.delivery_available = bool(supplier_data.get("delivery_available"))
    supplier.cities_served = list(supplier_data.get("cities_served") or [])
    supplier.notes = supplier_data.get("notes")
    supplier.is_active = True
    now = datetime.now(UTC)
    supplier.metadata_json = {
        **(supplier.metadata_json or {}),
        **(supplier_data.get("metadata") or {}),
        "verification_status": "approved",
        "onboarding_status": "active",
        "onboarding_source": "staging_promotion",
        "source_staging_supplier_id": promotion.source_supplier_id,
        "promotion_id": promotion.id,
        "source_revision": promotion.source_revision,
        "activated_at": now.isoformat(),
        "released_from_staging_at": now.isoformat(),
    }
    await session.flush()

    place = profile.get("place") or {}
    try:
        await upsert_primary_supplier_place(
            session,
            supplier,
            place,
            {
                "latitude": float(place["latitude"]),
                "longitude": float(place["longitude"]),
            },
            float(place.get("service_radius_km") or 50),
        )
        await replace_supplier_offerings(
            session,
            supplier,
            [
                {
                    "catalog_product_id": offering["catalog_product_id"],
                    "capabilities": offering.get("capabilities") or {},
                    "is_active": bool(offering.get("is_active", True)),
                    "notes": offering.get("notes"),
                }
                for offering in profile.get("offerings") or []
            ],
            required_schema_releases=required_schema_releases,
        )
        for offering in profile.get("offerings") or []:
            if offering.get("variants"):
                await replace_supplier_capability_variants(
                    session,
                    supplier.id,
                    str(offering["catalog_product_id"]),
                    offering.get("variants") or [],
                    schema_release_sha256_value=str(offering.get("schema_release_sha256") or ""),
                )
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=f"Staging profile cannot be copied: {exc}") from exc

    before = _routing_rule_dict(rule)
    _mark_routing_rule_released(rule, now=now, notes=data.notes)
    promotion.status = "completed"
    promotion.production_supplier_id = supplier.id
    promotion.notes = data.notes.strip() if data.notes else None
    promotion.confirmed_by = settings.admin_username
    promotion.completed_at = now
    audit_admin(
        session,
        "whatsapp_routing_rule_released_to_production",
        "whatsapp_routing_rule",
        rule.id,
        {
            "before": before,
            "after": _routing_rule_dict(rule),
            "supplier_id": supplier.id,
            "promotion_id": promotion.id,
            "source_revision": promotion.source_revision,
        },
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    staging_acknowledged = await acknowledge_staging_supplier_promotion(
        promotion.source_supplier_id,
        supplier.id,
        promotion.id,
    )
    if not staging_acknowledged:
        promotion.status = "cleanup_pending"
        promotion.last_error = "Production activated; staging profile cleanup is pending"
        await session.commit()
    return {
        "status": "released",
        "rule": _routing_rule_dict(rule),
        "promotion_id": promotion.id,
        "staging_acknowledged": staging_acknowledged,
    }


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/release/cleanup")
async def retry_staging_supplier_cleanup(
    rule_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    promotion = (
        await session.execute(
            select(SupplierPromotion)
            .where(
                SupplierPromotion.routing_rule_id == rule.id,
                SupplierPromotion.status.in_({"completed", "cleanup_pending"}),
            )
            .order_by(SupplierPromotion.completed_at.desc())
        )
    ).scalars().first()
    if not promotion or not promotion.production_supplier_id:
        raise HTTPException(status_code=404, detail="Completed supplier promotion not found")
    acknowledged = await acknowledge_staging_supplier_promotion(
        promotion.source_supplier_id,
        promotion.production_supplier_id,
        promotion.id,
    )
    if not acknowledged:
        promotion.status = "cleanup_pending"
        promotion.last_error = "Staging cleanup failed again"
        await session.commit()
        raise HTTPException(status_code=503, detail="Staging cleanup is still unavailable")
    promotion.status = "completed"
    promotion.last_error = None
    audit_admin(
        session,
        "supplier_promotion_staging_cleanup_completed",
        "supplier_promotion",
        promotion.id,
        {"routing_rule_id": rule.id},
    )
    await session.commit()
    return {"status": "completed", "promotion_id": promotion.id}


@router.post("/admin/api/settings/whatsapp-routing/check")
async def check_whatsapp_routing_rule(
    data: CheckWhatsAppRoutingPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    _country_code, _national_number, phone_e164 = _routing_phone_parts(
        data.country_code,
        data.national_number,
    )
    target = await whatsapp_routing_registry.decision_for_phone(session, phone_e164)
    return {"phone_e164": phone_e164, "target_environment": target}
