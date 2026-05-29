from enum import StrEnum

from sqlalchemy import Boolean, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class UserRole(StrEnum):
    unknown = "unknown"
    buyer = "buyer"
    supplier = "supplier"
    admin = "admin"


class BuyerType(StrEnum):
    unknown = "unknown"
    individual = "individual"
    business = "business"


class User(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "users"

    phone_e164: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    display_name: Mapped[str | None] = mapped_column(String(160))
    role: Mapped[UserRole] = mapped_column(String(24), index=True)
    preferred_language: Mapped[str] = mapped_column(String(16), default="en")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    buyer_profile: Mapped["Buyer | None"] = relationship(back_populates="user", uselist=False)
    supplier_profile: Mapped["Supplier | None"] = relationship(back_populates="user", uselist=False)


class Buyer(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "buyers"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    buyer_type: Mapped[BuyerType] = mapped_column(String(24), default=BuyerType.unknown, index=True)
    business_name: Mapped[str | None] = mapped_column(String(180))
    contact_person_name: Mapped[str | None] = mapped_column(String(180))
    default_location: Mapped[str | None] = mapped_column(String(180))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    location_address: Mapped[str | None] = mapped_column(Text)
    gstin: Mapped[str | None] = mapped_column(String(32))
    notes: Mapped[str | None] = mapped_column(Text)

    user: Mapped[User] = relationship(back_populates="buyer_profile")


class Supplier(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "suppliers"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    business_name: Mapped[str] = mapped_column(String(180), index=True)
    location: Mapped[str | None] = mapped_column(String(180), index=True)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    location_address: Mapped[str | None] = mapped_column(Text)
    service_radius_km: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(40), default="active", index=True)
    max_open_requests: Mapped[int | None] = mapped_column(Integer)
    rating: Mapped[float] = mapped_column(Float, default=0)
    average_response_minutes: Mapped[float | None] = mapped_column(Float)
    fulfillment_score: Mapped[float] = mapped_column(Float, default=0.5)
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    is_verified: Mapped[bool] = mapped_column(Boolean, default=False)

    user: Mapped[User] = relationship(back_populates="supplier_profile")
