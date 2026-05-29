"""add supplier delivery synchronization

Revision ID: 20260529_0003
Revises: 20260513_0002
Create Date: 2026-05-29
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20260529_0003"
down_revision = "20260513_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Human-readable request codes keep supplier replies attached to the correct buyer inquiry.
    op.add_column("inquiries", sa.Column("short_code", sa.String(length=24), nullable=True))
    op.create_index(op.f("ix_inquiries_short_code"), "inquiries", ["short_code"], unique=True)

    # Supplier controls prevent one supplier chat from being overloaded.
    op.add_column("suppliers", sa.Column("status", sa.String(length=40), nullable=False, server_default="active"))
    op.add_column("suppliers", sa.Column("max_open_requests", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_suppliers_status"), "suppliers", ["status"])

    # Supplier deliveries synchronize Yaar -> supplier and supplier -> Yaar legs.
    op.create_table(
        "supplier_deliveries",
        sa.Column("inquiry_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("supplier_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("quote_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("short_code", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("outbound_message_id", sa.String(length=120), nullable=True),
        sa.Column("supplier_score", sa.Float(), nullable=True),
        sa.Column("match_reasons", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"]),
        sa.ForeignKeyConstraint(["quote_id"], ["quotes.id"]),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_supplier_deliveries_inquiry_id"), "supplier_deliveries", ["inquiry_id"])
    op.create_index(op.f("ix_supplier_deliveries_outbound_message_id"), "supplier_deliveries", ["outbound_message_id"])
    op.create_index(op.f("ix_supplier_deliveries_quote_id"), "supplier_deliveries", ["quote_id"])
    op.create_index(op.f("ix_supplier_deliveries_replied_at"), "supplier_deliveries", ["replied_at"])
    op.create_index(op.f("ix_supplier_deliveries_sent_at"), "supplier_deliveries", ["sent_at"])
    op.create_index(op.f("ix_supplier_deliveries_short_code"), "supplier_deliveries", ["short_code"])
    op.create_index(op.f("ix_supplier_deliveries_status"), "supplier_deliveries", ["status"])
    op.create_index(op.f("ix_supplier_deliveries_supplier_id"), "supplier_deliveries", ["supplier_id"])

    op.add_column("quotes", sa.Column("supplier_delivery_id", postgresql.UUID(as_uuid=False), nullable=True))
    op.create_index(op.f("ix_quotes_supplier_delivery_id"), "quotes", ["supplier_delivery_id"])
    op.create_foreign_key(
        "fk_quotes_supplier_delivery_id_supplier_deliveries",
        "quotes",
        "supplier_deliveries",
        ["supplier_delivery_id"],
        ["id"],
    )


def downgrade() -> None:
    op.drop_constraint("fk_quotes_supplier_delivery_id_supplier_deliveries", "quotes", type_="foreignkey")
    op.drop_index(op.f("ix_quotes_supplier_delivery_id"), table_name="quotes")
    op.drop_column("quotes", "supplier_delivery_id")
    op.drop_table("supplier_deliveries")
    op.drop_index(op.f("ix_suppliers_status"), table_name="suppliers")
    op.drop_column("suppliers", "max_open_requests")
    op.drop_column("suppliers", "status")
    op.drop_index(op.f("ix_inquiries_short_code"), table_name="inquiries")
    op.drop_column("inquiries", "short_code")
