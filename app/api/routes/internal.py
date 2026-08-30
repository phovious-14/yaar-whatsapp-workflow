from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_session
from app.core.gcp_auth import (
    verify_production_promotion_oidc_token,
    verify_staging_directory_oidc_token,
    verify_staging_runtime_oidc_token,
)
from app.models.whatsapp_routing_rule import WhatsAppRoutingRule
from app.services.supplier_promotion import (
    build_staging_buyer_snapshot,
    build_staging_identity_directory,
    build_staging_rollback_snapshot,
    build_staging_supplier_snapshot,
    mark_staging_buyer_promoted,
    mark_staging_supplier_promoted,
    restore_staging_test_identity,
)


router = APIRouter()


class CompleteSupplierPromotionPayload(BaseModel):
    production_supplier_id: str
    promotion_id: str


class CompleteBuyerPromotionPayload(BaseModel):
    production_buyer_id: str


class RestoreStagingTestIdentityPayload(BaseModel):
    expected_identity_type: str
    expected_source_identity_id: str | None = None


class ProductSchemaReleasePayload(BaseModel):
    source_environment: str
    source_version: int
    source_schema_sha256: str
    schema_snapshot: dict[str, Any]


class StagingIdentityLookupPayload(BaseModel):
    phone_e164s: list[str] = Field(min_length=1, max_length=100)


@router.get(
    "/whatsapp-testers",
    dependencies=[Depends(verify_staging_directory_oidc_token)],
)
async def list_whatsapp_testers(
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "production"}:
        raise HTTPException(status_code=404, detail="Directory is available from production only")

    rules = (
        await session.execute(
            select(WhatsAppRoutingRule)
            .where(
                WhatsAppRoutingRule.deleted_at.is_(None),
                WhatsAppRoutingRule.released_at.is_(None),
                WhatsAppRoutingRule.target_environment == "staging",
            )
            .order_by(WhatsAppRoutingRule.label.asc(), WhatsAppRoutingRule.phone_e164.asc())
        )
    ).scalars().all()
    now = datetime.now(UTC)
    items = []
    for rule in rules:
        active = rule.enabled and (rule.expires_at is None or rule.expires_at > now)
        items.append(
            {
                "id": rule.id,
                "country_code": rule.country_code,
                "national_number": rule.national_number,
                "phone_e164": rule.phone_e164,
                "label": rule.label,
                "routing_state": "staging" if active else "quarantined",
                "expires_at": rule.expires_at.isoformat() if rule.expires_at else None,
                "selectable": active,
            }
        )
    return {"items": items}


@router.post(
    "/staging-identities/lookup",
    dependencies=[Depends(verify_production_promotion_oidc_token)],
)
async def lookup_staging_identities(
    data: StagingIdentityLookupPayload,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "staging"}:
        raise HTTPException(status_code=404, detail="Identity lookup is available from staging only")
    directory = await build_staging_identity_directory(session, data.phone_e164s)
    return {
        "items": [
            {"phone_e164": phone, **directory[phone]}
            for phone in dict.fromkeys(data.phone_e164s)
            if phone in directory
        ]
    }


@router.get(
    "/buyer-promotion-snapshots/{phone_e164}",
    dependencies=[Depends(verify_production_promotion_oidc_token)],
)
async def get_buyer_promotion_snapshot(
    phone_e164: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "staging"}:
        raise HTTPException(status_code=404, detail="Promotion snapshots are available from staging only")
    try:
        return await build_staging_buyer_snapshot(session, phone_e164)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/buyer-promotion-snapshots/{source_buyer_id}/promoted",
    dependencies=[Depends(verify_production_promotion_oidc_token)],
)
async def complete_buyer_promotion(
    source_buyer_id: str,
    data: CompleteBuyerPromotionPayload,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "staging"}:
        raise HTTPException(status_code=404, detail="Promotion snapshots are available from staging only")
    try:
        return await mark_staging_buyer_promoted(
            session,
            source_buyer_id,
            data.production_buyer_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get(
    "/test-identity-rollbacks/{phone_e164}",
    dependencies=[Depends(verify_production_promotion_oidc_token)],
)
async def preview_test_identity_rollback(
    phone_e164: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "staging"}:
        raise HTTPException(status_code=404, detail="Rollback previews are available from staging only")
    return await build_staging_rollback_snapshot(session, phone_e164)


@router.post(
    "/test-identity-rollbacks/{phone_e164}",
    dependencies=[Depends(verify_production_promotion_oidc_token)],
)
async def restore_test_identity_to_staging(
    phone_e164: str,
    data: RestoreStagingTestIdentityPayload,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "staging"}:
        raise HTTPException(status_code=404, detail="Rollback is available from staging only")
    try:
        return await restore_staging_test_identity(
            session,
            phone_e164,
            expected_identity_type=data.expected_identity_type,
            expected_source_identity_id=data.expected_source_identity_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get(
    "/supplier-promotion-snapshots/{phone_e164}",
    dependencies=[Depends(verify_production_promotion_oidc_token)],
)
async def get_supplier_promotion_snapshot(
    phone_e164: str,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "staging"}:
        raise HTTPException(status_code=404, detail="Promotion snapshots are available from staging only")
    try:
        return await build_staging_supplier_snapshot(session, phone_e164)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/supplier-promotion-snapshots/{source_supplier_id}/promoted",
    dependencies=[Depends(verify_production_promotion_oidc_token)],
)
async def complete_supplier_promotion(
    source_supplier_id: str,
    data: CompleteSupplierPromotionPayload,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "staging"}:
        raise HTTPException(status_code=404, detail="Promotion snapshots are available from staging only")
    try:
        return await mark_staging_supplier_promoted(
            session,
            source_supplier_id,
            data.production_supplier_id,
            data.promotion_id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/product-schema-releases/preview",
    dependencies=[Depends(verify_staging_runtime_oidc_token)],
)
async def preview_product_schema_release(
    data: ProductSchemaReleasePayload,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "production"}:
        raise HTTPException(status_code=404, detail="Schema releases are applied in production only")
    from app.services.product_schema_releases import assess_production_schema_release

    try:
        return await assess_production_schema_release(session, data.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/product-schema-releases/apply",
    dependencies=[Depends(verify_staging_runtime_oidc_token)],
)
async def apply_product_schema_release(
    data: ProductSchemaReleasePayload,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "production"}:
        raise HTTPException(status_code=404, detail="Schema releases are applied in production only")
    from app.services.product_schema_releases import apply_production_schema_release

    try:
        release, assessment = await apply_production_schema_release(
            session,
            data.model_dump(),
            released_by="staging-admin",
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    return {
        "status": "already_activated" if release.status == "activated" else "candidate",
        "release_id": release.id,
        "product_key": release.product_key,
        "source_version": release.source_version,
        "source_schema_sha256": release.source_schema_sha256,
        "production_version": release.production_version,
        "assessment": assessment,
    }


@router.post(
    "/product-schema-releases/activate",
    dependencies=[Depends(verify_staging_runtime_oidc_token)],
)
async def activate_product_schema_release(
    data: ProductSchemaReleasePayload,
    session: AsyncSession = Depends(get_session),
) -> dict:
    if settings.app_env not in {"local", "production"}:
        raise HTTPException(status_code=404, detail="Schema releases are activated in production only")
    from app.services.product_schema_releases import activate_production_schema_release

    try:
        release, assessment = await activate_production_schema_release(
            session,
            data.model_dump(),
            activated_by="staging-admin",
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    return {
        "status": "activated",
        "release_id": release.id,
        "product_key": release.product_key,
        "source_version": release.source_version,
        "source_schema_sha256": release.source_schema_sha256,
        "production_version": release.production_version,
        "assessment": assessment,
    }
