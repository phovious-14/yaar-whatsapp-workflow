"""add exact supplier capability variants

Revision ID: 20260903_0001
Revises: 20260828_0001
Create Date: 2026-09-03 00:01:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260903_0001"
down_revision: Union[str, Sequence[str], None] = "20260828_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "supplier_capability_variants",
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("supplier_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("supplier_product_offering_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("product_specification_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("product_key", sa.String(length=120), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=True),
        sa.Column("schema_release_sha256", sa.String(length=64), nullable=True),
        sa.Column("canonical_key", sa.String(length=1000), nullable=False),
        sa.Column("attributes_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("availability_status", sa.String(length=32), nullable=False),
        sa.Column("stock_quantity", sa.Numeric(precision=18, scale=3), nullable=True),
        sa.Column("stock_unit", sa.String(length=80), nullable=True),
        sa.Column("stock_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source", sa.String(length=80), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["product_specification_id"], ["product_specifications.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["supplier_product_offering_id"], ["supplier_product_offerings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "supplier_product_offering_id",
            "canonical_key",
            name="uq_supplier_capability_variant_key",
        ),
    )
    for name, columns in (
        ("ix_supplier_capability_variants_supplier_id", ["supplier_id"]),
        ("ix_supplier_capability_variants_supplier_product_offering_id", ["supplier_product_offering_id"]),
        ("ix_supplier_capability_variants_product_specification_id", ["product_specification_id"]),
        ("ix_supplier_capability_variants_product_key", ["product_key"]),
        ("ix_supplier_capability_variants_schema_release_sha256", ["schema_release_sha256"]),
        ("ix_supplier_capability_variants_availability_status", ["availability_status"]),
        ("ix_supplier_capability_variants_is_active", ["is_active"]),
        ("ix_supplier_capability_variant_product_active", ["product_key", "is_active"]),
        ("ix_supplier_capability_variant_supplier_active", ["supplier_id", "is_active"]),
    ):
        op.create_index(name, "supplier_capability_variants", columns)
    op.create_index(
        "ix_supplier_capability_variants_attributes_json",
        "supplier_capability_variants",
        ["attributes_json"],
        postgresql_using="gin",
    )


def downgrade() -> None:
    op.drop_index("ix_supplier_capability_variants_attributes_json", table_name="supplier_capability_variants")
    for name in (
        "ix_supplier_capability_variant_supplier_active",
        "ix_supplier_capability_variant_product_active",
        "ix_supplier_capability_variants_is_active",
        "ix_supplier_capability_variants_availability_status",
        "ix_supplier_capability_variants_schema_release_sha256",
        "ix_supplier_capability_variants_product_key",
        "ix_supplier_capability_variants_product_specification_id",
        "ix_supplier_capability_variants_supplier_product_offering_id",
        "ix_supplier_capability_variants_supplier_id",
    ):
        op.drop_index(name, table_name="supplier_capability_variants")
    op.drop_table("supplier_capability_variants")
