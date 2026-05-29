from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_session
from app.models.product import SupplierCategory
from app.models.user import Supplier, User, UserRole
from app.schemas.supplier import SupplierCreate, SupplierRead

router = APIRouter()


@router.post("", response_model=SupplierRead)
async def create_supplier(payload: SupplierCreate, session: AsyncSession = Depends(get_session)) -> Supplier:
    # Admin/local helper endpoint for adding suppliers without WhatsApp onboarding.
    user = User(phone_e164=payload.phone_e164, display_name=payload.business_name, role=UserRole.supplier)
    session.add(user)
    await session.flush()

    supplier = Supplier(user_id=user.id, business_name=payload.business_name, location=payload.location)
    session.add(supplier)
    await session.flush()

    categories = payload.categories or ["industrial hardware"]
    materials = payload.materials or [None]
    # Create category/material rows so the matching engine can find this supplier.
    for category in categories:
        for material in materials:
            session.add(
                SupplierCategory(
                    supplier_id=supplier.id,
                    category=category,
                    material=material,
                    city=payload.location,
                )
            )

    await session.commit()
    await session.refresh(supplier)
    return supplier


@router.get("", response_model=list[SupplierRead])
async def list_suppliers(session: AsyncSession = Depends(get_session)) -> list[Supplier]:
    result = await session.execute(select(Supplier).order_by(Supplier.created_at.desc()).limit(100))
    return list(result.scalars().all())
