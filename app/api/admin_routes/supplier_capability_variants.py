"""Admin API for exact supplier capability combinations."""

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_routes.shared import audit_admin, check_admin_auth
from app.core.database import get_session
from app.services.supplier_capability_variants import (
    list_supplier_capability_variants,
    replace_supplier_capability_variants,
)


router = APIRouter()


class SupplierCapabilityVariantPayload(BaseModel):
    attributes: dict[str, Any] = Field(default_factory=dict)
    availability_status: Literal["in_stock", "available_on_request", "out_of_stock"] = "in_stock"
    stock_quantity: float | None = Field(default=None, ge=0)
    stock_unit: str | None = Field(default=None, max_length=80)
    source: str | None = Field(default="admin", max_length=80)
    notes: str | None = Field(default=None, max_length=2000)


class ReplaceSupplierCapabilityVariantsPayload(BaseModel):
    variants: list[SupplierCapabilityVariantPayload] = Field(default_factory=list, max_length=500)
    schema_release_sha256: str | None = Field(default=None, min_length=64, max_length=64)


@router.get("/admin/api/suppliers/{supplier_id}/offerings/{catalog_product_id}/variants")
async def get_supplier_capability_variants(
    supplier_id: UUID,
    catalog_product_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    return {
        "status": "success",
        "variants": await list_supplier_capability_variants(
            session,
            str(supplier_id),
            catalog_product_id,
            active_only=True,
        ),
    }


@router.put("/admin/api/suppliers/{supplier_id}/offerings/{catalog_product_id}/variants")
async def replace_supplier_capability_variants_for_product(
    supplier_id: UUID,
    catalog_product_id: str,
    data: ReplaceSupplierCapabilityVariantsPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    try:
        variants = await replace_supplier_capability_variants(
            session,
            str(supplier_id),
            catalog_product_id,
            [item.model_dump() for item in data.variants],
            schema_release_sha256_value=data.schema_release_sha256,
        )
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    audit_admin(
        session,
        "supplier.capability_variants_replaced",
        "supplier",
        str(supplier_id),
        {"catalog_product_id": catalog_product_id, "variant_count": len(variants)},
    )
    await session.commit()
    return {"status": "success", "variants": variants}
