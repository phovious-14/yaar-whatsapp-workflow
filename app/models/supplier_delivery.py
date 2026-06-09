from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class InquirySupplierRouteStatus(StrEnum):
    sent = "sent"
    replied = "replied"
    no_response = "no_response"
    declined = "declined"
    failed = "failed"


class InquirySupplierRoute(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "inquiry_supplier_routes"

    inquiry_id: Mapped[str] = mapped_column(ForeignKey("inquiries.id"), index=True)
    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    status: Mapped[InquirySupplierRouteStatus] = mapped_column(String(40), default=InquirySupplierRouteStatus.sent, index=True)
    sent_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), index=True)
    replied_at: Mapped[DateTime | None] = mapped_column(DateTime(timezone=True), index=True)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    last_error: Mapped[str | None] = mapped_column(Text)


# Backward-compatible names for any old import while runtime is being rebuilt.
SupplierDelivery = InquirySupplierRoute
SupplierDeliveryStatus = InquirySupplierRouteStatus
