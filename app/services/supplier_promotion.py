from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import json
from typing import Any
from urllib.parse import urlsplit

import httpx
import structlog
from fastapi.concurrency import run_in_threadpool
from google.auth.transport.requests import Request
from google.oauth2.id_token import fetch_id_token
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.phone import phone_lookup_values
from app.models.inquiry import Inquiry
from app.models.message_log import MessageDirection, MessageLog
from app.models.outbox import OutboundMessageOutbox, OutboxStatus
from app.models.product_spec import SupplierCapabilityVariant, SupplierProductOffering
from app.models.supplier_delivery import InquirySupplierRoute
from app.models.supplier_place import SupplierPlace
from app.models.user import Buyer, Supplier, User, UserRole
from app.services.inquiry_policy import TERMINAL_INQUIRY_STATUSES
from app.services.product_specifications import get_template, schema_release_sha256
from app.services.supplier_places import primary_supplier_place, supplier_place_dict


logger = structlog.get_logger(__name__)

TRANSFERABLE_METADATA_KEYS = {
    "business_type",
    "contact_name",
    "custom_products",
    "gps",
    "gstin",
    "service_radius_km",
    "shop_address",
    "shop_area",
    "shop_maps_url",
    "shop_postal_code",
}


class SupplierPromotionUnavailable(RuntimeError):
    pass


def _check(key: str, label: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"key": key, "label": label, "ok": ok, "detail": detail}


async def build_staging_identity_directory(
    session: AsyncSession,
    phone_e164s: list[str],
) -> dict[str, dict[str, Any]]:
    """Classify routed numbers from staging profiles, never from tester labels."""
    phones = list(dict.fromkeys(str(phone).strip() for phone in phone_e164s if str(phone).strip()))
    lookup_to_phone = {
        lookup: phone
        for phone in phones
        for lookup in phone_lookup_values(phone, settings.default_country_code)
    }
    users = list(
        (
            await session.execute(
                select(User).where(User.phone.in_(set(lookup_to_phone)))
            )
        ).scalars()
    ) if lookup_to_phone else []
    user_ids = [user.id for user in users]
    buyers = list(
        (
            await session.execute(select(Buyer).where(Buyer.user_id.in_(user_ids)))
        ).scalars()
    ) if user_ids else []
    suppliers = list(
        (
            await session.execute(select(Supplier).where(Supplier.user_id.in_(user_ids)))
        ).scalars()
    ) if user_ids else []
    buyers_by_user = {buyer.user_id: buyer for buyer in buyers}
    suppliers_by_user = {supplier.user_id: supplier for supplier in suppliers}
    users_by_phone = {
        lookup_to_phone[user.phone]: user
        for user in users
        if user.phone in lookup_to_phone
    }

    directory: dict[str, dict[str, Any]] = {}
    for phone in phones:
        user = users_by_phone.get(phone)
        buyer = buyers_by_user.get(user.id) if user else None
        supplier = suppliers_by_user.get(user.id) if user else None
        if buyer and supplier:
            identity_type = "both"
        elif supplier:
            identity_type = "supplier"
        elif buyer:
            identity_type = "buyer"
        elif user:
            identity_type = "registered"
        else:
            identity_type = "unregistered"
        can_preview_supplier_release = bool(
            user
            and supplier
            and user.role in {UserRole.supplier, UserRole.both}
            and user.is_active
        )
        can_preview_buyer_release = bool(
            user
            and buyer
            and not supplier
            and user.role == UserRole.buyer
            and user.is_active
        )
        can_release_test_identity = identity_type in {"registered", "unregistered"}
        directory[phone] = {
            "type": identity_type,
            "user_id": user.id if user else None,
            "user_role": str(user.role) if user else None,
            "user_active": user.is_active if user else None,
            "display_name": user.name if user else None,
            "buyer_id": buyer.id if buyer else None,
            "supplier_id": supplier.id if supplier else None,
            "supplier_shop_name": supplier.shop_name if supplier else None,
            "supplier_active": supplier.is_active if supplier else None,
            "can_preview_supplier_release": can_preview_supplier_release,
            "supplier_release_block_reason": (
                None
                if can_preview_supplier_release
                else "No staging supplier profile is onboarded for this test number"
            ),
            "can_preview_buyer_release": can_preview_buyer_release,
            "buyer_release_block_reason": (
                None
                if can_preview_buyer_release
                else "No active buyer-only profile is available for this test number"
            ),
            "can_release_test_identity": can_release_test_identity,
        }
    return directory


async def build_staging_buyer_snapshot(
    session: AsyncSession,
    phone_e164: str,
) -> dict[str, Any]:
    user = (
        await session.execute(
            select(User).where(
                User.phone.in_(phone_lookup_values(phone_e164, settings.default_country_code))
            )
        )
    ).scalar_one_or_none()
    buyer = None
    if user:
        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
    if not user or not buyer or user.role != UserRole.buyer:
        raise LookupError("No buyer-only staging profile exists for this test number")

    active_inquiries = int(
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
    pending_outbox = int(
        (
            await session.execute(
                select(func.count(OutboundMessageOutbox.id)).where(
                    OutboundMessageOutbox.to_phone.in_(
                        phone_lookup_values(phone_e164, settings.default_country_code)
                    ),
                    OutboundMessageOutbox.status == OutboxStatus.pending,
                )
            )
        ).scalar_one()
        or 0
    )
    failed_inbound_messages = int(
        (
            await session.execute(
                select(func.count(MessageLog.id)).where(
                    MessageLog.phone.in_(
                        phone_lookup_values(phone_e164, settings.default_country_code)
                    ),
                    MessageLog.direction == MessageDirection.inbound,
                    or_(
                        MessageLog.source_environment == "staging",
                        MessageLog.source_environment.is_(None),
                    ),
                    MessageLog.processed.is_(False),
                    MessageLog.error_message.is_not(None),
                    MessageLog.created_at >= buyer.created_at,
                )
            )
        ).scalar_one()
        or 0
    )
    checks = [
        _check(
            "buyer_active",
            "Buyer identity is active",
            user.is_active,
            "Reactivate the staging buyer before release",
        ),
        _check(
            "active_inquiries",
            "No active staging requests",
            active_inquiries == 0,
            f"{active_inquiries} active buyer request(s) remain in staging",
        ),
        _check(
            "pending_outbox",
            "No pending outbound messages",
            pending_outbox == 0,
            f"{pending_outbox} outbound message(s) remain",
        ),
        _check(
            "failed_messages",
            "No unresolved inbound failures",
            failed_inbound_messages == 0,
            f"{failed_inbound_messages} failed inbound message(s) need review",
        ),
    ]
    profile = {
        "source_user_id": user.id,
        "source_buyer_id": buyer.id,
        "phone_e164": phone_e164,
        "user": {
            "name": user.name,
            "language": user.language,
            "privacy_consent_at": (
                user.privacy_consent_at.isoformat() if user.privacy_consent_at else None
            ),
            "privacy_policy_version": user.privacy_policy_version,
            "privacy_consent_source": user.privacy_consent_source,
        },
        "buyer": {
            "business_name": buyer.business_name,
            "location": buyer.location,
            "industry_type": buyer.industry_type,
        },
    }
    revision = hashlib.sha256(
        json.dumps(profile, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    return {
        "source_environment": "staging",
        "generated_at": datetime.now(UTC).isoformat(),
        "source_revision": revision,
        "ready": all(check["ok"] for check in checks),
        "checks": checks,
        "profile": profile,
    }


async def build_staging_rollback_snapshot(
    session: AsyncSession,
    phone_e164: str,
) -> dict[str, Any]:
    """Describe the staging identity that a released test route can return to."""
    directory = await build_staging_identity_directory(session, [phone_e164])
    identity = directory.get(phone_e164) or {"type": "unregistered"}
    identity_type = str(identity.get("type") or "unregistered")
    supported = identity_type in {"supplier", "buyer", "registered", "unregistered"}
    source_id = (
        identity.get("supplier_id")
        if identity_type == "supplier"
        else identity.get("buyer_id")
        if identity_type == "buyer"
        else identity.get("user_id")
    )
    checks = [
        _check(
            "identity_supported",
            "Staging identity can be restored",
            supported,
            "Resolve the mixed or invalid staging role before rollback",
        )
    ]
    profile = {
        "phone_e164": phone_e164,
        "identity_type": identity_type,
        "source_identity_id": source_id,
        "display_name": identity.get("display_name"),
        "supplier_shop_name": identity.get("supplier_shop_name"),
        "currently_active": bool(identity.get("user_active")),
    }
    revision = hashlib.sha256(
        json.dumps(profile, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    return {
        "source_environment": "staging",
        "generated_at": datetime.now(UTC).isoformat(),
        "source_revision": revision,
        "ready": all(check["ok"] for check in checks),
        "checks": checks,
        "profile": profile,
    }


async def build_staging_supplier_snapshot(
    session: AsyncSession,
    phone_e164: str,
) -> dict[str, Any]:
    user = (
        await session.execute(
            select(User).where(
                User.phone.in_(phone_lookup_values(phone_e164, settings.default_country_code))
            )
        )
    ).scalar_one_or_none()
    supplier = None
    if user:
        supplier = (
            await session.execute(select(Supplier).where(Supplier.user_id == user.id))
        ).scalar_one_or_none()
    if not user or not supplier or user.role not in {UserRole.supplier, UserRole.both}:
        raise LookupError("No staging supplier is onboarded for this test number")

    place = await primary_supplier_place(session, supplier.id)
    place_payload = supplier_place_dict(place, supplier)
    offerings = list(
        (
            await session.execute(
                select(SupplierProductOffering)
                .where(
                    SupplierProductOffering.supplier_id == supplier.id,
                    SupplierProductOffering.is_active.is_(True),
                )
                .order_by(SupplierProductOffering.product_name)
            )
        ).scalars()
    )
    schema_snapshots: dict[tuple[str, int | None], dict[str, Any] | None] = {}
    for offering in offerings:
        schema_key = (offering.product_key, offering.schema_version)
        if schema_key not in schema_snapshots:
            template = await get_template(
                session,
                offering.product_key,
                offering.schema_version,
            )
            schema_snapshots[schema_key] = template.snapshot() if template else None
    variants_by_offering: dict[str, list[dict[str, Any]]] = {}
    if offerings:
        variant_rows = list(
            (
                await session.execute(
                    select(SupplierCapabilityVariant).where(
                        SupplierCapabilityVariant.supplier_product_offering_id.in_([row.id for row in offerings]),
                        SupplierCapabilityVariant.is_active.is_(True),
                    )
                )
            ).scalars()
        )
        for variant in variant_rows:
            variants_by_offering.setdefault(variant.supplier_product_offering_id, []).append(
                {
                    "id": variant.id,
                    "canonical_key": variant.canonical_key,
                    "attributes": variant.attributes_json or {},
                    "availability_status": variant.availability_status,
                    "stock_quantity": float(variant.stock_quantity) if variant.stock_quantity is not None else None,
                    "stock_unit": variant.stock_unit,
                    "source": variant.source,
                    "is_active": variant.is_active,
                    "notes": variant.notes,
                }
            )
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
    pending_outbox = int(
        (
            await session.execute(
                select(func.count(OutboundMessageOutbox.id)).where(
                    OutboundMessageOutbox.to_phone.in_(
                        phone_lookup_values(phone_e164, settings.default_country_code)
                    ),
                    OutboundMessageOutbox.status == OutboxStatus.pending,
                )
            )
        ).scalar_one()
        or 0
    )
    failed_inbound_messages = int(
        (
            await session.execute(
                select(func.count(MessageLog.id)).where(
                    MessageLog.phone.in_(
                        phone_lookup_values(phone_e164, settings.default_country_code)
                    ),
                    MessageLog.direction == MessageDirection.inbound,
                    or_(
                        MessageLog.source_environment == "staging",
                        MessageLog.source_environment.is_(None),
                    ),
                    MessageLog.processed.is_(False),
                    MessageLog.error_message.is_not(None),
                    MessageLog.created_at >= supplier.created_at,
                )
            )
        ).scalar_one()
        or 0
    )

    metadata = supplier.metadata_json or {}
    approved = metadata.get("verification_status") == "approved"
    has_place = bool(
        place_payload
        and place_payload.get("latitude") is not None
        and place_payload.get("longitude") is not None
    )
    checks = [
        _check("supplier_active", "Supplier is active", supplier.is_active, "Activate the staging supplier before release"),
        _check("supplier_approved", "Supplier is approved", approved, "Complete admin verification before release"),
        _check("location", "Shop location is pinned", has_place, "Add the supplier shop pin and service radius"),
        _check("catalog", "Catalog is configured", bool(offerings), "Select at least one active product offering"),
        _check("active_work", "No active staging work", active_work == 0, f"{active_work} active routed request(s) remain"),
        _check("pending_outbox", "No pending outbound messages", pending_outbox == 0, f"{pending_outbox} outbound message(s) remain"),
        _check(
            "failed_messages",
            "No unresolved inbound failures",
            failed_inbound_messages == 0,
            f"{failed_inbound_messages} failed inbound message(s) need review",
        ),
    ]
    profile = {
        "source_supplier_id": supplier.id,
        "phone_e164": phone_e164,
        "user": {
            "name": user.name,
            "language": user.language,
            "privacy_consent_at": user.privacy_consent_at.isoformat() if user.privacy_consent_at else None,
            "privacy_policy_version": user.privacy_policy_version,
            "privacy_consent_source": user.privacy_consent_source,
        },
        "supplier": {
            "shop_name": supplier.shop_name,
            "location": supplier.location,
            "categories": supplier.categories or [],
            "products": supplier.products or [],
            "materials": supplier.materials or [],
            "minimum_order_qty": supplier.minimum_order_qty,
            "delivery_available": supplier.delivery_available,
            "cities_served": supplier.cities_served or [],
            "notes": supplier.notes,
            "metadata": {
                key: metadata[key]
                for key in TRANSFERABLE_METADATA_KEYS
                if key in metadata
            },
        },
        "place": place_payload,
        "offerings": [
            {
                "catalog_product_id": row.catalog_product_id,
                "product_key": row.product_key,
                "product_name": row.product_name,
                "schema_version": row.schema_version,
                "schema_snapshot": schema_snapshots.get((row.product_key, row.schema_version)),
                "schema_release_sha256": (
                    schema_release_sha256(
                        schema_snapshots[(row.product_key, row.schema_version)]
                    )
                    if schema_snapshots.get((row.product_key, row.schema_version))
                    else None
                ),
                "capabilities": row.capabilities_json or {},
                "variants": variants_by_offering.get(row.id, []),
                "is_active": row.is_active,
                "notes": row.notes,
            }
            for row in offerings
        ],
    }
    revision = hashlib.sha256(
        json.dumps(profile, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    return {
        "source_environment": "staging",
        "generated_at": datetime.now(UTC).isoformat(),
        "source_revision": revision,
        "ready": all(check["ok"] for check in checks),
        "checks": checks,
        "profile": profile,
    }


def _staging_base_url() -> str:
    configured = settings.staging_webhook_url.strip()
    parsed = urlsplit(configured)
    if not parsed.scheme or not parsed.netloc:
        raise SupplierPromotionUnavailable("The staging backend URL is not configured")
    return f"{parsed.scheme}://{parsed.netloc}"


async def _staging_request(method: str, path: str, payload: dict | None = None) -> dict:
    if settings.app_env == "local":
        raise SupplierPromotionUnavailable("Cross-environment promotion is unavailable locally")
    base_url = _staging_base_url()
    try:
        token = await run_in_threadpool(fetch_id_token, Request(), base_url)
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
            response = await client.request(
                method,
                f"{base_url}/api/v1/internal{path}",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
        if response.status_code == 404:
            raise LookupError(response.json().get("detail") or "Staging supplier was not found")
        response.raise_for_status()
        return response.json()
    except LookupError:
        raise
    except Exception as exc:
        logger.warning("staging_supplier_promotion_unavailable", path=path, error=str(exc))
        raise SupplierPromotionUnavailable(
            "Staging could not provide the supplier profile. Try again before releasing."
        ) from exc


async def load_staging_supplier_snapshot(phone_e164: str) -> dict[str, Any]:
    return await _staging_request("GET", f"/supplier-promotion-snapshots/{phone_e164}")


async def load_staging_buyer_snapshot(phone_e164: str) -> dict[str, Any]:
    return await _staging_request("GET", f"/buyer-promotion-snapshots/{phone_e164}")


async def load_staging_rollback_snapshot(phone_e164: str) -> dict[str, Any]:
    return await _staging_request("GET", f"/test-identity-rollbacks/{phone_e164}")


async def load_staging_identity_directory(
    phone_e164s: list[str],
) -> dict[str, dict[str, Any]]:
    if not phone_e164s:
        return {}
    response = await _staging_request(
        "POST",
        "/staging-identities/lookup",
        {"phone_e164s": list(dict.fromkeys(phone_e164s))},
    )
    items = response.get("items")
    if not isinstance(items, list):
        raise SupplierPromotionUnavailable("Staging returned an invalid identity directory")
    return {
        str(item["phone_e164"]): item
        for item in items
        if isinstance(item, dict) and item.get("phone_e164")
    }


async def acknowledge_staging_supplier_promotion(
    source_supplier_id: str,
    production_supplier_id: str,
    promotion_id: str,
) -> bool:
    try:
        await _staging_request(
            "POST",
            f"/supplier-promotion-snapshots/{source_supplier_id}/promoted",
            {
                "production_supplier_id": production_supplier_id,
                "promotion_id": promotion_id,
            },
        )
        return True
    except Exception as exc:
        logger.warning(
            "staging_supplier_promotion_ack_failed",
            source_supplier_id=source_supplier_id,
            promotion_id=promotion_id,
            error=str(exc),
        )
        return False


async def acknowledge_staging_buyer_promotion(
    source_buyer_id: str,
    production_buyer_id: str,
) -> bool:
    try:
        await _staging_request(
            "POST",
            f"/buyer-promotion-snapshots/{source_buyer_id}/promoted",
            {"production_buyer_id": production_buyer_id},
        )
        return True
    except Exception as exc:
        logger.warning(
            "staging_buyer_promotion_ack_failed",
            source_buyer_id=source_buyer_id,
            production_buyer_id=production_buyer_id,
            error=str(exc),
        )
        return False


async def reactivate_staging_test_identity(
    phone_e164: str,
    *,
    expected_identity_type: str,
    expected_source_identity_id: str | None,
) -> bool:
    try:
        await _staging_request(
            "POST",
            f"/test-identity-rollbacks/{phone_e164}",
            {
                "expected_identity_type": expected_identity_type,
                "expected_source_identity_id": expected_source_identity_id,
            },
        )
        return True
    except Exception as exc:
        logger.warning(
            "staging_test_identity_reactivation_failed",
            phone_e164=phone_e164,
            identity_type=expected_identity_type,
            error=str(exc),
        )
        return False


async def mark_staging_supplier_promoted(
    session: AsyncSession,
    source_supplier_id: str,
    production_supplier_id: str,
    promotion_id: str,
) -> dict[str, Any]:
    supplier = await session.get(Supplier, source_supplier_id)
    if not supplier:
        raise LookupError("Staging supplier was not found")
    user = await session.get(User, supplier.user_id)
    supplier.is_active = False
    if user:
        user.is_active = False
    supplier.metadata_json = {
        **(supplier.metadata_json or {}),
        "onboarding_status": "promoted",
        "promoted_to_production_at": datetime.now(UTC).isoformat(),
        "production_supplier_id": production_supplier_id,
        "promotion_id": promotion_id,
    }
    place = await primary_supplier_place(session, supplier.id)
    if place:
        place.is_active = False
    await session.commit()
    return {"status": "promoted", "source_supplier_id": supplier.id}


async def mark_staging_buyer_promoted(
    session: AsyncSession,
    source_buyer_id: str,
    production_buyer_id: str,
) -> dict[str, Any]:
    buyer = await session.get(Buyer, source_buyer_id)
    if not buyer:
        raise LookupError("Staging buyer was not found")
    user = await session.get(User, buyer.user_id)
    if not user or user.role != UserRole.buyer:
        raise LookupError("Staging identity is no longer a buyer-only account")
    user.is_active = False
    buyer.metadata_json = {
        **(buyer.metadata_json or {}),
        "promotion_status": "promoted",
        "promoted_to_production_at": datetime.now(UTC).isoformat(),
        "production_buyer_id": production_buyer_id,
    }
    await session.commit()
    return {"status": "promoted", "source_buyer_id": buyer.id}


async def restore_staging_test_identity(
    session: AsyncSession,
    phone_e164: str,
    *,
    expected_identity_type: str,
    expected_source_identity_id: str | None,
) -> dict[str, Any]:
    snapshot = await build_staging_rollback_snapshot(session, phone_e164)
    profile = snapshot["profile"]
    if not snapshot["ready"]:
        raise LookupError("The staging identity cannot be restored safely")
    if profile["identity_type"] != expected_identity_type:
        raise LookupError("The staging identity changed. Preview rollback again")
    if profile.get("source_identity_id") != expected_source_identity_id:
        raise LookupError("The staging profile changed. Preview rollback again")

    now = datetime.now(UTC)
    identity_type = profile["identity_type"]
    source_id = profile.get("source_identity_id")
    if identity_type == "supplier":
        supplier = await session.get(Supplier, source_id)
        if not supplier:
            raise LookupError("Staging supplier was not found")
        user = await session.get(User, supplier.user_id)
        if not user or user.role not in {UserRole.supplier, UserRole.both}:
            raise LookupError("Staging supplier ownership changed")
        supplier.is_active = True
        user.is_active = True
        supplier.metadata_json = {
            **(supplier.metadata_json or {}),
            "onboarding_status": "active",
            "promotion_status": "rolled_back_to_staging",
            "rolled_back_from_production_at": now.isoformat(),
        }
        place = await primary_supplier_place(session, supplier.id)
        if place:
            place.is_active = True
    elif identity_type == "buyer":
        buyer = await session.get(Buyer, source_id)
        if not buyer:
            raise LookupError("Staging buyer was not found")
        user = await session.get(User, buyer.user_id)
        if not user or user.role != UserRole.buyer:
            raise LookupError("Staging buyer ownership changed")
        user.is_active = True
        buyer.metadata_json = {
            **(buyer.metadata_json or {}),
            "promotion_status": "rolled_back_to_staging",
            "rolled_back_from_production_at": now.isoformat(),
        }
    elif identity_type == "registered":
        user = await session.get(User, source_id)
        if not user:
            raise LookupError("Staging user was not found")
        user.is_active = True

    await session.commit()
    return {
        "status": "restored",
        "identity_type": identity_type,
        "source_identity_id": source_id,
    }
