from sqlalchemy import Boolean, Float, ForeignKey, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class SupplierPlace(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "supplier_places"

    supplier_id: Mapped[str] = mapped_column(
        ForeignKey("suppliers.id", ondelete="CASCADE"),
        unique=True,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(40), default="manual")
    provider_place_id: Mapped[str | None] = mapped_column(String(255), index=True)
    source_url: Mapped[str | None] = mapped_column(Text)
    maps_url: Mapped[str | None] = mapped_column(Text)
    display_name: Mapped[str | None] = mapped_column(String(240))
    formatted_address: Mapped[str | None] = mapped_column(Text)
    area: Mapped[str | None] = mapped_column(String(180), index=True)
    city: Mapped[str | None] = mapped_column(String(180), index=True)
    state: Mapped[str | None] = mapped_column(String(180))
    postal_code: Mapped[str | None] = mapped_column(String(24), index=True)
    country_code: Mapped[str | None] = mapped_column(String(8))
    latitude: Mapped[float] = mapped_column(Float)
    longitude: Mapped[float] = mapped_column(Float)
    service_radius_km: Mapped[float] = mapped_column(Float, default=50.0)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)

    supplier = relationship("Supplier")
