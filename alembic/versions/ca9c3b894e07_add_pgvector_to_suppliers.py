"""add_pgvector_to_suppliers

Revision ID: ca9c3b894e07
Revises: c673e40bfe65
Create Date: 2026-06-17 05:51:32.102525
"""
from alembic import op
import sqlalchemy as sa


revision = 'ca9c3b894e07'
down_revision = 'c673e40bfe65'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    op.execute("ALTER TABLE suppliers ADD COLUMN IF NOT EXISTS embedding vector(768);")


def downgrade() -> None:
    op.execute("ALTER TABLE suppliers DROP COLUMN IF EXISTS embedding;")


