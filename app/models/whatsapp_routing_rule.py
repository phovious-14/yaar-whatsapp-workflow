from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class WhatsAppRoutingRule(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "whatsapp_routing_rules"

    country_code: Mapped[str] = mapped_column(String(4))
    national_number: Mapped[str] = mapped_column(String(16))
    phone_e164: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    target_environment: Mapped[str] = mapped_column(String(20), default="staging", index=True)
    label: Mapped[str | None] = mapped_column(String(120))
    notes: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    released_by: Mapped[str | None] = mapped_column(String(120))
    release_notes: Mapped[str | None] = mapped_column(Text)
    status_forward_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    created_by: Mapped[str | None] = mapped_column(String(120))
    updated_by: Mapped[str | None] = mapped_column(String(120))
