from enum import StrEnum

from sqlalchemy import Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class OutboxStatus(StrEnum):
    pending = "pending"
    sent = "sent"
    failed = "failed"


class OutboundMessageOutbox(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "outbound_message_outbox"

    dedupe_key: Mapped[str] = mapped_column(String(220), unique=True, index=True)
    source_message_id: Mapped[str] = mapped_column(String(160), index=True)
    source_environment: Mapped[str | None] = mapped_column(String(20), index=True)
    to_phone: Mapped[str] = mapped_column(String(24), index=True)
    message_kind: Mapped[str] = mapped_column(String(40))
    body_text: Mapped[str] = mapped_column(Text)
    payload_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    status: Mapped[OutboxStatus] = mapped_column(
        String(20),
        default=OutboxStatus.pending,
        index=True,
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    provider_message_id: Mapped[str | None] = mapped_column(String(160), index=True)
    last_error: Mapped[str | None] = mapped_column(Text)
