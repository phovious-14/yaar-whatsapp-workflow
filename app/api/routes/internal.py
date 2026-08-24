from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_session
from app.core.gcp_auth import (
    verify_production_promotion_oidc_token,
    verify_staging_directory_oidc_token,
)
from app.models.whatsapp_routing_rule import WhatsAppRoutingRule
from app.services.supplier_promotion import (
    build_staging_supplier_snapshot,
    mark_staging_supplier_promoted,
)


router = APIRouter()


class CompleteSupplierPromotionPayload(BaseModel):
    production_supplier_id: str
    promotion_id: str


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
