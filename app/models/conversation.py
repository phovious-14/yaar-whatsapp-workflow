from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class Conversation(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "conversations"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    whatsapp_phone: Mapped[str] = mapped_column(String(24), index=True)
    role: Mapped[str] = mapped_column(String(24), index=True)
    state: Mapped[str] = mapped_column(String(80), default="idle", index=True)
    active_inquiry_id: Mapped[str | None] = mapped_column(String(80), index=True)
    active_quote_id: Mapped[str | None] = mapped_column(String(80), index=True)
    language: Mapped[str] = mapped_column(String(16), default="en")
    last_intent: Mapped[str | None] = mapped_column(String(80))
    last_message_text: Mapped[str | None] = mapped_column(Text)
    memory_json: Mapped[dict] = mapped_column(JSONB, default=dict)
