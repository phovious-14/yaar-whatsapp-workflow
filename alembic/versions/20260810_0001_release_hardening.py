"""release hardening for idempotency, route lifecycle, and app support

Revision ID: 20260810_0001
Revises: 20260808_0001
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260810_0001"
down_revision = "20260808_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("inquiries", sa.Column("client_request_id", sa.String(length=128), nullable=True))
    op.create_index("ix_inquiries_client_request_id", "inquiries", ["client_request_id"], unique=False)
    op.create_unique_constraint(
        "uq_buyer_inquiry_client_request",
        "inquiries",
        ["buyer_id", "client_request_id"],
    )

    op.execute(
        """
        DELETE FROM inquiry_supplier_routes AS duplicate
        USING inquiry_supplier_routes AS keeper
        WHERE duplicate.inquiry_id = keeper.inquiry_id
          AND duplicate.supplier_id = keeper.supplier_id
          AND (duplicate.created_at, duplicate.id) < (keeper.created_at, keeper.id)
        """
    )
    op.create_unique_constraint(
        "uq_inquiry_supplier_route",
        "inquiry_supplier_routes",
        ["inquiry_id", "supplier_id"],
    )

    op.create_table(
        "support_requests",
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("phone", sa.String(length=24), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column("category", sa.String(length=40), nullable=False, server_default="general"),
        sa.Column("channel", sa.String(length=20), nullable=False, server_default="app"),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False, server_default="open"),
        sa.Column("admin_response", sa.Text(), nullable=True),
        sa.Column("assigned_to", sa.String(length=160), nullable=True),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("user_id", "phone", "role", "category", "channel", "status", "assigned_to"):
        op.create_index(f"ix_support_requests_{column}", "support_requests", [column])

    op.execute(
        """
        INSERT INTO support_requests (
            id, user_id, phone, role, category, channel, message, status,
            metadata_json, created_at, updated_at
        )
        SELECT
            id, user_id, COALESCE(phone, ''), COALESCE(role, 'buyer'), 'general',
            COALESCE(raw_payload->>'channel', 'app'), COALESCE(text, ''),
            CASE WHEN processed THEN 'resolved' ELSE 'open' END,
            jsonb_build_object('migrated_from_message_log', true), created_at, updated_at
        FROM message_logs
        WHERE message_type = 'support_request'
        ON CONFLICT (id) DO NOTHING
        """
    )


def downgrade() -> None:
    op.drop_table("support_requests")
    op.drop_constraint("uq_inquiry_supplier_route", "inquiry_supplier_routes", type_="unique")
    op.drop_constraint("uq_buyer_inquiry_client_request", "inquiries", type_="unique")
    op.drop_index("ix_inquiries_client_request_id", table_name="inquiries")
    op.drop_column("inquiries", "client_request_id")
