from sqlalchemy import String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class ProductSpecification(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "product_specifications"

    category_key: Mapped[str] = mapped_column(String(120), index=True)
    product_key: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    product_name: Mapped[str] = mapped_column(String(180))  # Same as template label
    aliases: Mapped[list] = mapped_column(JSONB, default=list)
    required_fields: Mapped[list] = mapped_column(JSONB, default=list)
    optional_fields: Mapped[list] = mapped_column(JSONB, default=list)
    fields: Mapped[list] = mapped_column(JSONB, default=list)
