"""preserve quote history and enforce one current supplier quote

Revision ID: 20260728_0002
Revises: 20260728_0001
"""

import sqlalchemy as sa
from alembic import op


revision = "20260728_0002"
down_revision = "20260728_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "quotes",
        sa.Column(
            "is_current",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )
    op.execute(
        """
        WITH ranked AS (
            SELECT id,
                   row_number() OVER (
                       PARTITION BY inquiry_id, supplier_id
                       ORDER BY created_at DESC, id DESC
                   ) AS version_rank
            FROM quotes
        )
        UPDATE quotes AS quote
        SET is_current = false
        FROM ranked
        WHERE quote.id = ranked.id
          AND ranked.version_rank > 1
        """
    )
    op.create_index("ix_quotes_is_current", "quotes", ["is_current"])
    op.create_index(
        "ux_quotes_one_current_per_supplier_inquiry",
        "quotes",
        ["inquiry_id", "supplier_id"],
        unique=True,
        postgresql_where=sa.text("is_current"),
    )


def downgrade() -> None:
    op.drop_index("ux_quotes_one_current_per_supplier_inquiry", table_name="quotes")
    op.drop_index("ix_quotes_is_current", table_name="quotes")
    op.drop_column("quotes", "is_current")
