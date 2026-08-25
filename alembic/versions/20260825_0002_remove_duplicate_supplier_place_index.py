"""remove duplicate supplier place index

Revision ID: 20260825_0002
Revises: 20260825_0001
Create Date: 2026-08-25 00:02:00
"""

from typing import Sequence, Union

from alembic import op


revision: str = "20260825_0002"
down_revision: Union[str, Sequence[str], None] = "20260825_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # supplier_places_supplier_id_key already covers this unique lookup.
    op.execute("DROP INDEX IF EXISTS ix_supplier_places_supplier_id")


def downgrade() -> None:
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS ix_supplier_places_supplier_id "
        "ON supplier_places (supplier_id)"
    )
