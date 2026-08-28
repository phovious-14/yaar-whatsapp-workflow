"""support product schema release candidates

Revision ID: 20260828_0001
Revises: 20260827_0001
Create Date: 2026-08-28 00:01:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "20260828_0001"
down_revision: Union[str, Sequence[str], None] = "20260827_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column("product_schema_releases", "production_specification_id", nullable=True)
    op.alter_column("product_schema_releases", "production_version", nullable=True)
    op.add_column(
        "product_schema_releases",
        sa.Column("activated_by", sa.String(length=160), nullable=True),
    )
    op.add_column(
        "product_schema_releases",
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("product_schema_releases", "activated_at")
    op.drop_column("product_schema_releases", "activated_by")
    op.alter_column("product_schema_releases", "production_version", nullable=False)
    op.alter_column("product_schema_releases", "production_specification_id", nullable=False)
