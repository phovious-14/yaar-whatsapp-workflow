from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class SupportRequestStatus(StrEnum):
    open = "open"
    in_progress = "in_progress"
    waiting_for_user = "waiting_for_user"
    resolved = "resolved"


class SupportRequest(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "support_requests"

    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True)
    phone: Mapped[str] = mapped_column(String(24), index=True)
    role: Mapped[str] = mapped_column(String(24), index=True)
    category: Mapped[str] = mapped_column(String(40), default="general", index=True)
    channel: Mapped[str] = mapped_column(String(20), default="app", index=True)
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[SupportRequestStatus] = mapped_column(
        String(24), default=SupportRequestStatus.open, index=True
    )
    admin_response: Mapped[str | None] = mapped_column(Text)
    assigned_to: Mapped[str | None] = mapped_column(String(160), index=True)
    responded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)
