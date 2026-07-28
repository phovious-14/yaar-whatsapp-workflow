from sqlalchemy import Boolean, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class Quote(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "quotes"

    inquiry_id: Mapped[str] = mapped_column(ForeignKey("inquiries.id"), index=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    raw_reply: Mapped[str | None] = mapped_column(Text)
    structured_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    price: Mapped[float | None] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(String(8), default="INR")
    unit: Mapped[str | None] = mapped_column(String(40))
    availability: Mapped[str | None] = mapped_column(String(120), index=True)
    delivery_time: Mapped[str | None] = mapped_column(String(160))
    minimum_order_qty: Mapped[int | None] = mapped_column(Integer)
    notes: Mapped[str | None] = mapped_column(Text)
