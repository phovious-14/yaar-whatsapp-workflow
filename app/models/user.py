from enum import StrEnum

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, synonym

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class UserRole(StrEnum):
    unknown = "unknown"
    buyer = "buyer"
    supplier = "supplier"
    both = "both"
    admin = "admin"


class User(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "users"

    phone: Mapped[str] = mapped_column(String(24), unique=True, index=True)
    name: Mapped[str | None] = mapped_column(String(160))
    role: Mapped[UserRole] = mapped_column(String(24), default=UserRole.unknown, index=True)
    language: Mapped[str] = mapped_column(String(16), default="en")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    privacy_consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    privacy_policy_version: Mapped[str | None] = mapped_column(String(24))
    privacy_consent_source: Mapped[str | None] = mapped_column(String(80))

    buyer_profile: Mapped["Buyer | None"] = relationship(back_populates="user", uselist=False)
    supplier_profile: Mapped["Supplier | None"] = relationship(back_populates="user", uselist=False)

    phone_e164 = synonym("phone")
    display_name = synonym("name")
    preferred_language = synonym("language")


class Buyer(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "buyers"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    business_name: Mapped[str | None] = mapped_column(String(180))
    location: Mapped[str | None] = mapped_column(String(180), index=True)
    industry_type: Mapped[str | None] = mapped_column(String(120), index=True)
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)

    user: Mapped[User] = relationship(back_populates="buyer_profile")


class Supplier(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "suppliers"

    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), unique=True, index=True)
    shop_name: Mapped[str] = mapped_column(String(180), index=True)
    location: Mapped[str | None] = mapped_column(String(180), index=True)
    categories: Mapped[list] = mapped_column(JSONB, default=list)
    products: Mapped[list] = mapped_column(JSONB, default=list)
    materials: Mapped[list] = mapped_column(JSONB, default=list)
    minimum_order_qty: Mapped[int | None] = mapped_column(Integer)
    delivery_available: Mapped[bool] = mapped_column(Boolean, default=False)
    cities_served: Mapped[list] = mapped_column(JSONB, default=list)
    response_score: Mapped[float] = mapped_column(Float, default=0.0)
    quote_quality_score: Mapped[float] = mapped_column(Float, default=0.0)
    conversion_score: Mapped[float] = mapped_column(Float, default=0.0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    notes: Mapped[str | None] = mapped_column(Text)
    metadata_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    credit_balance: Mapped[int] = mapped_column(Integer, default=5)
    
    # pgvector embedding representation of the supplier's profile
    from pgvector.sqlalchemy import Vector
    embedding: Mapped[list[float] | None] = mapped_column(Vector(768))

    user: Mapped[User] = relationship(back_populates="supplier_profile")

    business_name = synonym("shop_name")
