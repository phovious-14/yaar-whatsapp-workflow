from enum import StrEnum

from sqlalchemy import Boolean, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, synonym

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class MessageDirection(StrEnum):
    inbound = "inbound"
    outbound = "outbound"


class MessageProviderStatus(StrEnum):
    received = "received"
    queued = "queued"
    sent = "sent"
    delivered = "delivered"
    read = "read"
    failed = "failed"


class MessageLog(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "message_logs"

    whatsapp_message_id: Mapped[str | None] = mapped_column(String(160), unique=True, index=True)
    phone: Mapped[str | None] = mapped_column(String(24), index=True)
    source_environment: Mapped[str | None] = mapped_column(String(20), index=True)
    direction: Mapped[MessageDirection] = mapped_column(String(20), index=True)
    role: Mapped[str | None] = mapped_column(String(24), index=True)
    message_type: Mapped[str] = mapped_column(String(40), default="text")
    raw_payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    text: Mapped[str | None] = mapped_column(Text)
    processed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    provider_status: Mapped[MessageProviderStatus] = mapped_column(String(40), default=MessageProviderStatus.received)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True)
    inquiry_id: Mapped[str | None] = mapped_column(ForeignKey("inquiries.id"), index=True)
    quote_id: Mapped[str | None] = mapped_column(ForeignKey("quotes.id"), index=True)
    error_message: Mapped[str | None] = mapped_column(Text)

    provider_message_id = synonym("whatsapp_message_id")
    from_phone = synonym("phone")
    to_phone = synonym("phone")
    body_text = synonym("text")
    payload_json = synonym("raw_payload")
