from sqlalchemy import Boolean, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class Product(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "products"

    canonical_name: Mapped[str] = mapped_column(String(180), unique=True, index=True)
    aliases: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(String(120), index=True)
    material: Mapped[str | None] = mapped_column(String(120), index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class SupplierCategory(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "supplier_categories"
    __table_args__ = (UniqueConstraint("supplier_id", "category", "material", name="uq_supplier_category_material"),)

    supplier_id: Mapped[str] = mapped_column(ForeignKey("suppliers.id"), index=True)
    category: Mapped[str] = mapped_column(String(120), index=True)
    material: Mapped[str | None] = mapped_column(String(120), index=True)
    city: Mapped[str | None] = mapped_column(String(120), index=True)
    is_priority: Mapped[bool] = mapped_column(Boolean, default=False)

