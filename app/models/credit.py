from enum import StrEnum
from sqlalchemy import ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class CreditTransactionType(StrEnum):
    purchase = "purchase"
    deduction = "deduction"
    refund = "refund"
    admin_adjustment = "admin_adjustment"


class PaymentStatus(StrEnum):
    pending = "pending"
    success = "success"
    failed = "failed"


class SupplierCreditTransaction(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "supplier_credit_transactions"

    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    transaction_type: Mapped[CreditTransactionType] = mapped_column(String(40), index=True)
    amount: Mapped[int] = mapped_column(Integer)
    balance_after: Mapped[int] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)


class SupplierPaymentTransaction(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "supplier_payment_transactions"

    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    txnid: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    amount: Mapped[float] = mapped_column(Numeric(10, 2))
    credits: Mapped[int] = mapped_column(Integer)
    status: Mapped[PaymentStatus] = mapped_column(String(40), default=PaymentStatus.pending, index=True)
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)
