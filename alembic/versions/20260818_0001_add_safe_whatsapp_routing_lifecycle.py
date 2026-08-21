"""add safe WhatsApp routing lifecycle

Revision ID: 20260818_0001
Revises: 20260817_0001
"""

import sqlalchemy as sa
from alembic import op


revision = "20260818_0001"
down_revision = "20260817_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "outbound_message_outbox",
        sa.Column("source_environment", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "message_logs",
        sa.Column("source_environment", sa.String(length=20), nullable=True),
    )
    op.create_index(
        "ix_outbound_message_outbox_source_environment",
        "outbound_message_outbox",
        ["source_environment"],
    )
    op.create_index(
        "ix_message_logs_source_environment",
        "message_logs",
        ["source_environment"],
    )
    op.add_column(
        "whatsapp_routing_rules",
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "whatsapp_routing_rules",
        sa.Column("released_by", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "whatsapp_routing_rules",
        sa.Column("release_notes", sa.Text(), nullable=True),
    )
    op.add_column(
        "whatsapp_routing_rules",
        sa.Column("status_forward_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_whatsapp_routing_rules_released_at",
        "whatsapp_routing_rules",
        ["released_at"],
    )
    op.create_index(
        "ix_whatsapp_routing_rules_status_forward_until",
        "whatsapp_routing_rules",
        ["status_forward_until"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_whatsapp_routing_rules_status_forward_until",
        table_name="whatsapp_routing_rules",
    )
    op.drop_index(
        "ix_whatsapp_routing_rules_released_at",
        table_name="whatsapp_routing_rules",
    )
    op.drop_column("whatsapp_routing_rules", "status_forward_until")
    op.drop_column("whatsapp_routing_rules", "release_notes")
    op.drop_column("whatsapp_routing_rules", "released_by")
    op.drop_column("whatsapp_routing_rules", "released_at")
    op.drop_index("ix_message_logs_source_environment", table_name="message_logs")
    op.drop_index(
        "ix_outbound_message_outbox_source_environment",
        table_name="outbound_message_outbox",
    )
    op.drop_column("message_logs", "source_environment")
    op.drop_column("outbound_message_outbox", "source_environment")
