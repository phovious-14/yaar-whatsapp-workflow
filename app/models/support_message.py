from enum import StrEnum

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class SupportMessageSender(StrEnum):
    user = "user"
    admin = "admin"


class SupportMessage(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "support_messages"

    support_request_id: Mapped[str] = mapped_column(
        ForeignKey("support_requests.id", ondelete="CASCADE"), index=True
    )
    sender: Mapped[SupportMessageSender] = mapped_column(String(16), index=True)
    message: Mapped[str] = mapped_column(Text)
