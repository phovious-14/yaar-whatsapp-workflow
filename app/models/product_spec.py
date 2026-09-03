from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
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
    status: Mapped[str] = mapped_column(String(24), default="published", index=True)
    published_version: Mapped[int] = mapped_column(Integer, default=1)
    draft_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProductSpecificationVersion(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "product_specification_versions"
    __table_args__ = (
        UniqueConstraint("product_specification_id", "version_number", name="uq_product_spec_version"),
    )

    product_specification_id: Mapped[str] = mapped_column(
        ForeignKey("product_specifications.id", ondelete="CASCADE"), index=True
    )
    version_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    product_name: Mapped[str] = mapped_column(String(180))
    aliases: Mapped[list] = mapped_column(JSONB, default=list)
    source_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    published_by: Mapped[str | None] = mapped_column(String(160), nullable=True)


class ProductSpecificationField(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "product_specification_fields"
    __table_args__ = (
        UniqueConstraint("version_id", "field_key", name="uq_product_spec_version_field"),
    )

    version_id: Mapped[str] = mapped_column(
        ForeignKey("product_specification_versions.id", ondelete="CASCADE"), index=True
    )
    field_key: Mapped[str] = mapped_column(String(80))
    label: Mapped[str] = mapped_column(String(160))
    question: Mapped[str] = mapped_column(Text)
    requirement_level: Mapped[str] = mapped_column(String(24), default="required")
    display_order: Mapped[int] = mapped_column(Integer, default=0)
    input_type: Mapped[str] = mapped_column(String(32), default="text")
    unit_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    options_json: Mapped[list] = mapped_column(JSONB, default=list)
    aliases_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    validation_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    condition_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    allow_custom: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_unknown: Mapped[bool] = mapped_column(Boolean, default=False)
    asked_from: Mapped[str] = mapped_column(String(24), default="buyer")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class ProductSpecificationResource(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "product_specification_resources"

    product_specification_id: Mapped[str | None] = mapped_column(
        ForeignKey("product_specifications.id", ondelete="CASCADE"), nullable=True, index=True
    )
    version_id: Mapped[str | None] = mapped_column(
        ForeignKey("product_specification_versions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    source_type: Mapped[str] = mapped_column(String(24))
    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    mime_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    content_sha256: Mapped[str] = mapped_column(String(64), index=True)
    extracted_text: Mapped[str] = mapped_column(Text)
    parse_status: Mapped[str] = mapped_column(String(24), default="ready", index=True)
    parse_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_by: Mapped[str | None] = mapped_column(String(160), nullable=True)


class ProductSchemaRelease(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "product_schema_releases"
    __table_args__ = (
        UniqueConstraint(
            "source_environment",
            "product_key",
            "source_schema_sha256",
            name="uq_product_schema_release_source",
        ),
    )

    source_environment: Mapped[str] = mapped_column(String(24), default="staging")
    product_key: Mapped[str] = mapped_column(String(120), index=True)
    source_version: Mapped[int] = mapped_column(Integer)
    source_schema_sha256: Mapped[str] = mapped_column(String(64), index=True)
    source_snapshot_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    production_specification_id: Mapped[str | None] = mapped_column(
        ForeignKey("product_specifications.id", ondelete="RESTRICT"), nullable=True, index=True
    )
    production_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="candidate", index=True)
    released_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    released_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    activated_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SupplierProductOffering(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "supplier_product_offerings"
    __table_args__ = (
        UniqueConstraint("supplier_id", "catalog_product_id", name="uq_supplier_catalog_product"),
    )

    supplier_id: Mapped[str] = mapped_column(
        ForeignKey("suppliers.id", ondelete="CASCADE"), index=True
    )
    catalog_product_id: Mapped[str] = mapped_column(String(120), index=True)
    product_specification_id: Mapped[str | None] = mapped_column(
        ForeignKey("product_specifications.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_key: Mapped[str] = mapped_column(String(120), index=True)
    product_name: Mapped[str] = mapped_column(String(180))
    schema_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schema_release_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    capabilities_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


class SupplierCapabilityVariant(UUIDMixin, TimestampMixin, Base):
    """One exact supplier-stock combination for a catalog product."""

    __tablename__ = "supplier_capability_variants"
    __table_args__ = (
        UniqueConstraint(
            "supplier_product_offering_id",
            "canonical_key",
            name="uq_supplier_capability_variant_key",
        ),
        Index("ix_supplier_capability_variant_product_active", "product_key", "is_active"),
        Index("ix_supplier_capability_variant_supplier_active", "supplier_id", "is_active"),
    )

    supplier_id: Mapped[str] = mapped_column(
        ForeignKey("suppliers.id", ondelete="CASCADE"), index=True
    )
    supplier_product_offering_id: Mapped[str] = mapped_column(
        ForeignKey("supplier_product_offerings.id", ondelete="CASCADE"), index=True
    )
    product_specification_id: Mapped[str | None] = mapped_column(
        ForeignKey("product_specifications.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_key: Mapped[str] = mapped_column(String(120), index=True)
    schema_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    schema_release_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    canonical_key: Mapped[str] = mapped_column(String(1000))
    attributes_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    availability_status: Mapped[str] = mapped_column(String(32), default="in_stock", index=True)
    stock_quantity: Mapped[float | None] = mapped_column(Numeric(18, 3), nullable=True)
    stock_unit: Mapped[str | None] = mapped_column(String(80), nullable=True)
    stock_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source: Mapped[str] = mapped_column(String(80), default="admin")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
