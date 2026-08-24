"""Admin endpoints for credit configuration and reporting."""

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_routes.shared import check_admin_auth
from app.core.database import get_session
from app.models.credit import (
    CreditTransactionType,
    PaymentStatus,
    SupplierCreditTransaction,
    SupplierPaymentTransaction,
)
from app.models.inquiry import Inquiry
from app.models.system_setting import SystemSetting
from app.models.user import Supplier, User


router = APIRouter()


@router.get("/admin/api/settings/credit-system")
async def get_credit_system_setting(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    setting = (
        await session.execute(
            select(SystemSetting).where(SystemSetting.key == "credit_system_enabled")
        )
    ).scalar_one_or_none()
    return {"enabled": setting is None or setting.value.lower() == "true"}


@router.post("/admin/api/settings/credit-system")
async def update_credit_system_setting(
    data: dict,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    enabled = data.get("enabled", True)
    setting = (
        await session.execute(
            select(SystemSetting).where(SystemSetting.key == "credit_system_enabled")
        )
    ).scalar_one_or_none()
    if setting is not None:
        setting.value = str(enabled).lower()
    else:
        session.add(
            SystemSetting(
                key="credit_system_enabled",
                value=str(enabled).lower(),
            )
        )
    await session.commit()
    return {"status": "success", "enabled": enabled}


@router.get("/admin/api/credits/transactions")
async def get_credit_transactions(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    results = (
        await session.execute(
            select(SupplierCreditTransaction, Supplier, User)
            .join(Supplier, Supplier.id == SupplierCreditTransaction.supplier_id)
            .join(User, User.id == Supplier.user_id)
            .order_by(SupplierCreditTransaction.created_at.desc())
        )
    ).all()

    inquiry_ids = {
        inquiry_id
        for transaction, _, _ in results
        if (inquiry_id := (transaction.metadata_json or {}).get("inquiry_id"))
    }
    inquiries: dict[str, Inquiry] = {}
    if inquiry_ids:
        inquiry_rows = (
            await session.execute(select(Inquiry).where(Inquiry.id.in_(inquiry_ids)))
        ).scalars().all()
        inquiries = {inquiry.id: inquiry for inquiry in inquiry_rows}

    items = []
    for transaction, supplier, user in results:
        inquiry_id = (transaction.metadata_json or {}).get("inquiry_id")
        inquiry = inquiries.get(inquiry_id) if inquiry_id else None
        inquiry_info = None
        if inquiry:
            inquiry_info = {
                "id": inquiry.id,
                "short_code": (inquiry.metadata_json or {}).get("short_code")
                or f"YQ-{inquiry.id[:6].upper()}",
                "product_name": (inquiry.metadata_json or {}).get("product_name")
                or "hardware item",
            }
        items.append(
            {
                "id": transaction.id,
                "supplier_id": supplier.id,
                "shop_name": supplier.shop_name,
                "phone": user.phone,
                "transaction_type": transaction.transaction_type,
                "amount": transaction.amount,
                "balance_after": transaction.balance_after,
                "description": transaction.description,
                "metadata": transaction.metadata_json,
                "created_at": transaction.created_at,
                "inquiry": inquiry_info,
            }
        )
    return items


@router.get("/admin/api/credits/stats")
async def get_credit_stats(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    total_purchased = (
        await session.execute(
            select(func.sum(SupplierCreditTransaction.amount)).where(
                SupplierCreditTransaction.transaction_type == CreditTransactionType.purchase
            )
        )
    ).scalar() or 0
    total_revenue = float(
        (
            await session.execute(
                select(func.sum(SupplierPaymentTransaction.amount)).where(
                    SupplierPaymentTransaction.status == PaymentStatus.success
                )
            )
        ).scalar()
        or 0.0
    )
    total_spent = abs(
        (
            await session.execute(
                select(func.sum(SupplierCreditTransaction.amount)).where(
                    SupplierCreditTransaction.transaction_type == CreditTransactionType.deduction
                )
            )
        ).scalar()
        or 0
    )
    total_balance = (
        await session.execute(select(func.sum(Supplier.credit_balance)))
    ).scalar() or 0
    return {
        "total_purchased": int(total_purchased),
        "total_revenue": total_revenue,
        "total_spent": int(total_spent),
        "total_outstanding_balance": int(total_balance),
    }
