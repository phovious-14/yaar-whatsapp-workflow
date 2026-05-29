from enum import StrEnum

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class QuoteStatus(StrEnum):
    pending = "pending"
    received = "received"
    invalid = "invalid"
    expired = "expired"
    selected = "selected"


class Quote(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "quotes"

    inquiry_id: Mapped[str] = mapped_column(ForeignKey("inquiries.id"), index=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    supplier_delivery_id: Mapped[str | None] = mapped_column(ForeignKey("supplier_deliveries.id"), index=True)
    status: Mapped[QuoteStatus] = mapped_column(String(40), default=QuoteStatus.pending, index=True)

    raw_text: Mapped[str | None] = mapped_column(Text)
    price_per_unit: Mapped[float | None] = mapped_column(Numeric(12, 2))
    total_price: Mapped[float | None] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    stock_available: Mapped[bool | None] = mapped_column(Boolean)
    available_quantity: Mapped[int | None] = mapped_column(Integer)
    eta_hours: Mapped[int | None] = mapped_column(Integer)
    minimum_order_quantity: Mapped[int | None] = mapped_column(Integer)
    notes: Mapped[str | None] = mapped_column(Text)
    parse_confidence: Mapped[float | None] = mapped_column(Float)
    supplier_score: Mapped[float | None] = mapped_column(Float)
    parsed_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    expires_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), index=True)
