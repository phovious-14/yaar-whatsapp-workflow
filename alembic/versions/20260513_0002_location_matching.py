"""add gps fields for location matching

Revision ID: 20260513_0002
Revises: 20260512_0001
Create Date: 2026-05-13
"""
from alembic import op
import sqlalchemy as sa

revision = "20260513_0002"
down_revision = "20260512_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Buyer GPS is stored to speed up future nearby supplier matching.
    op.add_column("buyers", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("buyers", sa.Column("longitude", sa.Float(), nullable=True))
    op.add_column("buyers", sa.Column("location_address", sa.Text(), nullable=True))

    # Supplier GPS is collected during WhatsApp onboarding.
    op.add_column("suppliers", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("suppliers", sa.Column("longitude", sa.Float(), nullable=True))
    op.add_column("suppliers", sa.Column("location_address", sa.Text(), nullable=True))

    # Inquiry GPS captures the location relevant to this specific sourcing request.
    op.add_column("inquiries", sa.Column("latitude", sa.Float(), nullable=True))
    op.add_column("inquiries", sa.Column("longitude", sa.Float(), nullable=True))
    op.add_column("inquiries", sa.Column("location_address", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("inquiries", "location_address")
    op.drop_column("inquiries", "longitude")
    op.drop_column("inquiries", "latitude")
    op.drop_column("suppliers", "location_address")
    op.drop_column("suppliers", "longitude")
    op.drop_column("suppliers", "latitude")
    op.drop_column("buyers", "location_address")
    op.drop_column("buyers", "longitude")
    op.drop_column("buyers", "latitude")
