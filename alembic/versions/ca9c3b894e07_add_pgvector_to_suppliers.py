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
    # Enable pgvector extension
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    # Add embedding column to suppliers table
    import pgvector.sqlalchemy
    op.add_column("suppliers", sa.Column("embedding", pgvector.sqlalchemy.Vector(768), nullable=True))


def downgrade() -> None:
    op.drop_column("suppliers", "embedding")


