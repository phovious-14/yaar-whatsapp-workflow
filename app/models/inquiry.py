from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class InquiryStatus(StrEnum):
    draft_inquiry = "draft_inquiry"
    missing_specs = "missing_specs"
    ready_to_route = "ready_to_route"
    routed_to_suppliers = "routed_to_suppliers"
    waiting_for_quotes = "waiting_for_quotes"
    quote_incomplete = "quote_incomplete"
    quotes_ready = "quotes_ready"
    buyer_reviewing = "buyer_reviewing"
    supplier_selected = "supplier_selected"
    closed = "closed"
    cancelled = "cancelled"
    expired = "expired"
    human_review = "human_review"


class Inquiry(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "inquiries"
    __table_args__ = (
        UniqueConstraint("buyer_id", "client_request_id", name="uq_buyer_inquiry_client_request"),
    )

    buyer_id: Mapped[str] = mapped_column(ForeignKey("buyers.id"), index=True)
    client_request_id: Mapped[str | None] = mapped_column(String(128), index=True)
    raw_message: Mapped[str] = mapped_column(Text)
    structured_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[InquiryStatus] = mapped_column(String(40), default=InquiryStatus.draft_inquiry, index=True)
    missing_fields: Mapped[list] = mapped_column(JSONB, default=list)
    location: Mapped[str | None] = mapped_column(String(180), index=True)
    urgency: Mapped[str | None] = mapped_column(String(80), index=True)
    expires_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), index=True)
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)
