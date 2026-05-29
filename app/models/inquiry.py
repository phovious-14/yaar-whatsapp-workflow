from enum import StrEnum

from sqlalchemy import DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class InquiryStatus(StrEnum):
    received = "received"
    needs_clarification = "needs_clarification"
    matching = "matching"
    routed = "routed"
    collecting_quotes = "collecting_quotes"
    summarized = "summarized"
    expired = "expired"
    cancelled = "cancelled"


class Inquiry(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "inquiries"

    buyer_id: Mapped[str] = mapped_column(ForeignKey("buyers.id"), index=True)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"), index=True)
    raw_text: Mapped[str] = mapped_column(Text)
    normalized_text: Mapped[str | None] = mapped_column(Text)
    short_code: Mapped[str | None] = mapped_column(String(24), unique=True, index=True)
    status: Mapped[InquiryStatus] = mapped_column(String(40), default=InquiryStatus.received, index=True)

    product_type: Mapped[str | None] = mapped_column(String(180), index=True)
    specification: Mapped[str | None] = mapped_column(String(240))
    material: Mapped[str | None] = mapped_column(String(120), index=True)
    quantity: Mapped[int | None] = mapped_column(Integer)
    unit: Mapped[str | None] = mapped_column(String(40))
    urgency: Mapped[str | None] = mapped_column(String(80), index=True)
    location: Mapped[str | None] = mapped_column(String(180), index=True)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    location_address: Mapped[str | None] = mapped_column(Text)

    extraction_confidence: Mapped[float | None] = mapped_column(Float)
    duplicate_of_inquiry_id: Mapped[str | None] = mapped_column(ForeignKey("inquiries.id"))
    clarification_question: Mapped[str | None] = mapped_column(Text)
    extracted_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    expires_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), index=True)
