"""add editable WhatsApp routing rules

Revision ID: 20260817_0001
Revises: 20260811_0001
"""

from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260817_0001"
down_revision = "20260811_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "whatsapp_routing_rules",
        sa.Column("country_code", sa.String(length=4), nullable=False),
        sa.Column("national_number", sa.String(length=16), nullable=False),
        sa.Column("phone_e164", sa.String(length=24), nullable=False),
        sa.Column("target_environment", sa.String(length=20), nullable=False, server_default="staging"),
        sa.Column("label", sa.String(length=120), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.String(length=120), nullable=True),
        sa.Column("updated_by", sa.String(length=120), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("phone_e164", name="uq_whatsapp_routing_rules_phone_e164"),
    )
    op.create_index("ix_whatsapp_routing_rules_phone_e164", "whatsapp_routing_rules", ["phone_e164"])
    op.create_index("ix_whatsapp_routing_rules_target_environment", "whatsapp_routing_rules", ["target_environment"])
    op.create_index("ix_whatsapp_routing_rules_enabled", "whatsapp_routing_rules", ["enabled"])
    op.create_index("ix_whatsapp_routing_rules_expires_at", "whatsapp_routing_rules", ["expires_at"])
    op.create_index("ix_whatsapp_routing_rules_deleted_at", "whatsapp_routing_rules", ["deleted_at"])

    table = sa.table(
        "whatsapp_routing_rules",
        sa.column("id", postgresql.UUID(as_uuid=False)),
        sa.column("country_code", sa.String),
        sa.column("national_number", sa.String),
        sa.column("phone_e164", sa.String),
        sa.column("target_environment", sa.String),
        sa.column("label", sa.String),
        sa.column("enabled", sa.Boolean),
        sa.column("created_by", sa.String),
        sa.column("updated_by", sa.String),
        sa.column("created_at", sa.DateTime(timezone=True)),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    now = datetime.now(UTC)
    existing_numbers = ["9974628189", "6355236068", "9276818825"]
    op.bulk_insert(
        table,
        [
            {
                "id": str(uuid4()),
                "country_code": "91",
                "national_number": number,
                "phone_e164": f"91{number}",
                "target_environment": "staging",
                "label": "Migrated staging tester",
                "enabled": True,
                "created_by": "migration",
                "updated_by": "migration",
                "created_at": now,
                "updated_at": now,
            }
            for number in existing_numbers
        ],
    )


def downgrade() -> None:
    op.drop_index("ix_whatsapp_routing_rules_deleted_at", table_name="whatsapp_routing_rules")
    op.drop_index("ix_whatsapp_routing_rules_expires_at", table_name="whatsapp_routing_rules")
    op.drop_index("ix_whatsapp_routing_rules_enabled", table_name="whatsapp_routing_rules")
    op.drop_index("ix_whatsapp_routing_rules_target_environment", table_name="whatsapp_routing_rules")
    op.drop_index("ix_whatsapp_routing_rules_phone_e164", table_name="whatsapp_routing_rules")
    op.drop_table("whatsapp_routing_rules")
