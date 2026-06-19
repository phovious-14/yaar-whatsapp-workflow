"""add_system_settings

Revision ID: f1a8e99bc10b
Revises: e892c99db10a
Create Date: 2026-06-19 19:15:00.000000
"""
from alembic import op
import sqlalchemy as sa

revision = 'f1a8e99bc10b'
down_revision = 'e892c99db10a'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('system_settings',
        sa.Column('key', sa.String(length=255), nullable=False),
        sa.Column('value', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('key')
    )


def downgrade() -> None:
    op.drop_table('system_settings')
