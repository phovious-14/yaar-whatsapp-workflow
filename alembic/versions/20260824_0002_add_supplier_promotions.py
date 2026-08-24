"""add auditable supplier promotions

Revision ID: 20260824_0002
Revises: 20260824_0001
Create Date: 2026-08-24 00:02:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260824_0002"
down_revision: Union[str, Sequence[str], None] = "20260824_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "supplier_promotions",
        sa.Column("routing_rule_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("phone_e164", sa.String(length=24), nullable=False),
        sa.Column("source_supplier_id", sa.String(length=64), nullable=False),
        sa.Column("source_revision", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("snapshot_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("readiness_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("conflicts_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("production_supplier_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=160), nullable=True),
        sa.Column("confirmed_by", sa.String(length=160), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["production_supplier_id"],
            ["suppliers.id"],
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["routing_rule_id"],
            ["whatsapp_routing_rules.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "routing_rule_id",
            "source_revision",
            name="uq_supplier_promotion_rule_revision",
        ),
    )
    op.create_index(
        op.f("ix_supplier_promotions_phone_e164"),
        "supplier_promotions",
        ["phone_e164"],
    )
    op.create_index(
        op.f("ix_supplier_promotions_production_supplier_id"),
        "supplier_promotions",
        ["production_supplier_id"],
    )
    op.create_index(
        op.f("ix_supplier_promotions_routing_rule_id"),
        "supplier_promotions",
        ["routing_rule_id"],
    )
    op.create_index(
        op.f("ix_supplier_promotions_source_revision"),
        "supplier_promotions",
        ["source_revision"],
    )
    op.create_index(
        op.f("ix_supplier_promotions_source_supplier_id"),
        "supplier_promotions",
        ["source_supplier_id"],
    )
    op.create_index(
        op.f("ix_supplier_promotions_status"),
        "supplier_promotions",
        ["status"],
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_supplier_promotions_status"), table_name="supplier_promotions")
    op.drop_index(
        op.f("ix_supplier_promotions_source_supplier_id"),
        table_name="supplier_promotions",
    )
    op.drop_index(
        op.f("ix_supplier_promotions_source_revision"),
        table_name="supplier_promotions",
    )
    op.drop_index(
        op.f("ix_supplier_promotions_routing_rule_id"),
        table_name="supplier_promotions",
    )
    op.drop_index(
        op.f("ix_supplier_promotions_production_supplier_id"),
        table_name="supplier_promotions",
    )
    op.drop_index(op.f("ix_supplier_promotions_phone_e164"), table_name="supplier_promotions")
    op.drop_table("supplier_promotions")
