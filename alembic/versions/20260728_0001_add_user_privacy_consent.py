"""add durable WhatsApp privacy consent

Revision ID: 20260728_0001
Revises: 20260727_0002
"""

import sqlalchemy as sa
from alembic import op


revision = "20260728_0001"
down_revision = "20260727_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("privacy_consent_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("privacy_policy_version", sa.String(length=24), nullable=True),
    )
    op.add_column(
        "users",
        sa.Column("privacy_consent_source", sa.String(length=80), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("users", "privacy_consent_source")
    op.drop_column("users", "privacy_policy_version")
    op.drop_column("users", "privacy_consent_at")
