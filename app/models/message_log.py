from enum import StrEnum

from sqlalchemy import ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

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

    direction: Mapped[MessageDirection] = mapped_column(String(20), index=True)
    provider: Mapped[str] = mapped_column(String(40), default="whatsapp")
    provider_message_id: Mapped[str | None] = mapped_column(String(120), unique=True, index=True)
    provider_status: Mapped[MessageProviderStatus] = mapped_column(String(40), default=MessageProviderStatus.received)
    from_phone: Mapped[str | None] = mapped_column(String(24), index=True)
    to_phone: Mapped[str | None] = mapped_column(String(24), index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True)
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id"), index=True)
    inquiry_id: Mapped[str | None] = mapped_column(ForeignKey("inquiries.id"), index=True)
    quote_id: Mapped[str | None] = mapped_column(ForeignKey("quotes.id"), index=True)
    message_type: Mapped[str] = mapped_column(String(40), default="text")
    body_text: Mapped[str | None] = mapped_column(Text)
    payload_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    error_message: Mapped[str | None] = mapped_column(Text)

