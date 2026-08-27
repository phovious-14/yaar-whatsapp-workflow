"""add product schema release contracts

Revision ID: 20260827_0001
Revises: 20260825_0003
Create Date: 2026-08-27 00:01:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260827_0001"
down_revision: Union[str, Sequence[str], None] = "20260825_0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "product_schema_releases",
        sa.Column("source_environment", sa.String(length=24), nullable=False),
        sa.Column("product_key", sa.String(length=120), nullable=False),
        sa.Column("source_version", sa.Integer(), nullable=False),
        sa.Column("source_schema_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "source_snapshot_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "production_specification_id",
            postgresql.UUID(as_uuid=False),
            nullable=False,
        ),
        sa.Column("production_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("released_by", sa.String(length=160), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["production_specification_id"],
            ["product_specifications.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "source_environment",
            "product_key",
            "source_schema_sha256",
            name="uq_product_schema_release_source",
        ),
    )
    op.create_index(
        op.f("ix_product_schema_releases_product_key"),
        "product_schema_releases",
        ["product_key"],
    )
    op.create_index(
        op.f("ix_product_schema_releases_production_specification_id"),
        "product_schema_releases",
        ["production_specification_id"],
    )
    op.create_index(
        op.f("ix_product_schema_releases_source_schema_sha256"),
        "product_schema_releases",
        ["source_schema_sha256"],
    )
    op.create_index(
        op.f("ix_product_schema_releases_status"),
        "product_schema_releases",
        ["status"],
    )
    op.add_column(
        "supplier_product_offerings",
        sa.Column("schema_release_sha256", sa.String(length=64), nullable=True),
    )
    op.create_index(
        op.f("ix_supplier_product_offerings_schema_release_sha256"),
        "supplier_product_offerings",
        ["schema_release_sha256"],
    )
    op.execute("ALTER TABLE product_schema_releases ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_index(
        op.f("ix_supplier_product_offerings_schema_release_sha256"),
        table_name="supplier_product_offerings",
    )
    op.drop_column("supplier_product_offerings", "schema_release_sha256")
    op.drop_index(op.f("ix_product_schema_releases_status"), table_name="product_schema_releases")
    op.drop_index(
        op.f("ix_product_schema_releases_source_schema_sha256"),
        table_name="product_schema_releases",
    )
    op.drop_index(
        op.f("ix_product_schema_releases_production_specification_id"),
        table_name="product_schema_releases",
    )
    op.drop_index(
        op.f("ix_product_schema_releases_product_key"),
        table_name="product_schema_releases",
    )
    op.drop_table("product_schema_releases")
