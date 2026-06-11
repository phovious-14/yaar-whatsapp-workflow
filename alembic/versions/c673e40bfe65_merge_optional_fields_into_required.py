"""merge_optional_fields_into_required

Revision ID: c673e40bfe65
Revises: 3dee065c75f0
Create Date: 2026-06-11 19:42:01.171118
"""
from alembic import op
import sqlalchemy as sa


revision = 'c673e40bfe65'
down_revision = '3dee065c75f0'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE product_specifications "
        "SET required_fields = COALESCE(required_fields, '[]'::jsonb) || COALESCE(optional_fields, '[]'::jsonb), "
        "    optional_fields = '[]'::jsonb;"
    )


def downgrade() -> None:
    pass

