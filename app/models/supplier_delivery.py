from enum import StrEnum

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class SupplierDeliveryStatus(StrEnum):
    pending = "pending"
    sent = "sent"
    delivered = "delivered"
    replied = "replied"
    ambiguous = "ambiguous"
    expired = "expired"
    failed = "failed"


class SupplierDelivery(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "supplier_deliveries"

    inquiry_id: Mapped[str] = mapped_column(ForeignKey("inquiries.id"), index=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    quote_id: Mapped[str | None] = mapped_column(ForeignKey("quotes.id"), index=True)
    short_code: Mapped[str] = mapped_column(String(24), index=True)
    status: Mapped[SupplierDeliveryStatus] = mapped_column(
        String(40),
        default=SupplierDeliveryStatus.pending,
        index=True,
    )
    outbound_message_id: Mapped[str | None] = mapped_column(String(120), index=True)
    supplier_score: Mapped[float | None] = mapped_column(Float)
    match_reasons: Mapped[dict] = mapped_column(JSONB, default=dict)
    sent_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), index=True)
    replied_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), index=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
