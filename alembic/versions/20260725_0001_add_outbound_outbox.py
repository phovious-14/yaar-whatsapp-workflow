"""add durable outbound message outbox

Revision ID: 20260725_0001
Revises: f1a8e99bc10b
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "20260725_0001"
down_revision = "f1a8e99bc10b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "outbound_message_outbox",
        sa.Column("dedupe_key", sa.String(length=220), nullable=False),
        sa.Column("source_message_id", sa.String(length=160), nullable=False),
        sa.Column("to_phone", sa.String(length=24), nullable=False),
        sa.Column("message_kind", sa.String(length=40), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=False),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("provider_message_id", sa.String(length=160), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_outbound_message_outbox_dedupe_key"),
        "outbound_message_outbox",
        ["dedupe_key"],
        unique=True,
    )
    op.create_index(
        op.f("ix_outbound_message_outbox_source_message_id"),
        "outbound_message_outbox",
        ["source_message_id"],
    )
    op.create_index(
        op.f("ix_outbound_message_outbox_to_phone"),
        "outbound_message_outbox",
        ["to_phone"],
    )
    op.create_index(
        op.f("ix_outbound_message_outbox_status"),
        "outbound_message_outbox",
        ["status"],
    )
    op.create_index(
        op.f("ix_outbound_message_outbox_provider_message_id"),
        "outbound_message_outbox",
        ["provider_message_id"],
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_outbound_message_outbox_provider_message_id"),
        table_name="outbound_message_outbox",
    )
    op.drop_index(
        op.f("ix_outbound_message_outbox_status"),
        table_name="outbound_message_outbox",
    )
    op.drop_index(
        op.f("ix_outbound_message_outbox_to_phone"),
        table_name="outbound_message_outbox",
    )
    op.drop_index(
        op.f("ix_outbound_message_outbox_source_message_id"),
        table_name="outbound_message_outbox",
    )
    op.drop_index(
        op.f("ix_outbound_message_outbox_dedupe_key"),
        table_name="outbound_message_outbox",
    )
    op.drop_table("outbound_message_outbox")
