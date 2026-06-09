from sqlalchemy import ForeignKey, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class ConversationState(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "conversation_state"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    active_inquiry_id: Mapped[str | None] = mapped_column(ForeignKey("inquiries.id"), index=True)
    current_state: Mapped[str] = mapped_column(String(80), default="registered", index=True)
    last_intent: Mapped[str | None] = mapped_column(String(80))
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)


# Keep the old class name so the simple WhatsApp shell does not need broad imports changed.
Conversation = ConversationState
