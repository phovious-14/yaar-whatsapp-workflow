"""add indexed spatial supplier matching

Revision ID: 20260825_0001
Revises: 20260824_0002
Create Date: 2026-08-25 00:01:00
"""

from typing import Sequence, Union

from alembic import op


revision: str = "20260825_0001"
down_revision: Union[str, Sequence[str], None] = "20260824_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Staging already has PostGIS in public. Installing production in the same
    # schema keeps one portable query across both managed databases.
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public")
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_supplier_places_location_geography
        ON supplier_places
        USING GIST (
            (ST_SetSRID(ST_MakePoint(longitude, latitude), 4326)::geography)
        )
        WHERE is_active = true
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_supplier_offerings_active_catalog_supplier
        ON supplier_product_offerings (catalog_product_id, supplier_id)
        WHERE is_active = true
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_supplier_offerings_active_key_supplier
        ON supplier_product_offerings (product_key, supplier_id)
        WHERE is_active = true
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_supplier_routes_active_capacity
        ON inquiry_supplier_routes (supplier_id)
        WHERE status IN ('queued', 'sent', 'failed', 'no_response')
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_supplier_routes_active_capacity")
    op.execute("DROP INDEX IF EXISTS ix_supplier_offerings_active_key_supplier")
    op.execute("DROP INDEX IF EXISTS ix_supplier_offerings_active_catalog_supplier")
    op.execute("DROP INDEX IF EXISTS ix_supplier_places_location_geography")
