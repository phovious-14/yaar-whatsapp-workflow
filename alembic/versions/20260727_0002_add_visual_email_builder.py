"""add visual email builder fields

Revision ID: 20260727_0002
Revises: 20260727_0001
"""

from alembic import op


revision = "20260727_0002"
down_revision = "20260727_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE email_campaigns ADD COLUMN design_json jsonb")
    op.execute("ALTER TABLE email_campaigns ADD COLUMN html_body text")
    op.execute("ALTER TABLE email_campaigns ADD COLUMN plain_text text")


def downgrade() -> None:
    op.execute("ALTER TABLE email_campaigns DROP COLUMN IF EXISTS plain_text")
    op.execute("ALTER TABLE email_campaigns DROP COLUMN IF EXISTS html_body")
    op.execute("ALTER TABLE email_campaigns DROP COLUMN IF EXISTS design_json")
