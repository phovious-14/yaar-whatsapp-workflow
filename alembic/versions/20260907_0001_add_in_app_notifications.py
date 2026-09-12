"""add durable in-app notifications

Revision ID: 20260907_0001
Revises: 20260903_0001
Create Date: 2026-09-07 00:01:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260907_0001"
down_revision: Union[str, Sequence[str], None] = "20260903_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "in_app_notifications",
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("event_key", sa.String(length=220), nullable=True),
        sa.Column("title", sa.String(length=180), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=40), nullable=False),
        sa.Column("priority", sa.String(length=20), nullable=False),
        sa.Column("data_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_key"),
    )
    op.create_index("ix_in_app_notifications_user_id", "in_app_notifications", ["user_id"])
    op.create_index("ix_in_app_notifications_event_key", "in_app_notifications", ["event_key"])
    op.create_index("ix_in_app_notifications_category", "in_app_notifications", ["category"])
    op.create_index("ix_in_app_notifications_read_at", "in_app_notifications", ["read_at"])
    op.create_index(
        "ix_in_app_notifications_user_unread_created",
        "in_app_notifications",
        ["user_id", "read_at", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_in_app_notifications_user_unread_created", table_name="in_app_notifications")
    op.drop_index("ix_in_app_notifications_read_at", table_name="in_app_notifications")
    op.drop_index("ix_in_app_notifications_category", table_name="in_app_notifications")
    op.drop_index("ix_in_app_notifications_event_key", table_name="in_app_notifications")
    op.drop_index("ix_in_app_notifications_user_id", table_name="in_app_notifications")
    op.drop_table("in_app_notifications")
