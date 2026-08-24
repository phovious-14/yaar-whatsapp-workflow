from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class SupplierPromotion(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "supplier_promotions"
    __table_args__ = (
        UniqueConstraint(
            "routing_rule_id",
            "source_revision",
            name="uq_supplier_promotion_rule_revision",
        ),
    )

    routing_rule_id: Mapped[str] = mapped_column(
        ForeignKey("whatsapp_routing_rules.id", ondelete="RESTRICT"),
        index=True,
    )
    phone_e164: Mapped[str] = mapped_column(String(24), index=True)
    source_supplier_id: Mapped[str] = mapped_column(String(64), index=True)
    source_revision: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(24), default="ready", index=True)
    snapshot_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    readiness_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    conflicts_json: Mapped[list] = mapped_column(JSONB, default=list)
    production_supplier_id: Mapped[str | None] = mapped_column(
        ForeignKey("suppliers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    confirmed_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
