"""harden spatial extension and backend tables

Revision ID: 20260825_0003
Revises: 20260825_0002
Create Date: 2026-08-25 00:03:00
"""

from typing import Sequence, Union

from alembic import op


revision: str = "20260825_0003"
down_revision: Union[str, Sequence[str], None] = "20260825_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


BACKEND_ONLY_TABLES = (
    "product_specification_versions",
    "product_specification_fields",
    "product_specification_resources",
    "supplier_places",
    "supplier_product_offerings",
    "supplier_promotions",
)


def _create_spatial_index(schema: str) -> None:
    op.execute(
        f"""
        CREATE INDEX IF NOT EXISTS ix_supplier_places_location_geography
        ON supplier_places
        USING GIST (
            ({schema}.ST_SetSRID({schema}.ST_MakePoint(longitude, latitude), 4326)::{schema}.geography)
        )
        WHERE is_active = true
        """
    )


def upgrade() -> None:
    # No application table stores a PostGIS type; only this expression index
    # depends on it, so the extension can safely live outside the API schema.
    op.execute("DROP INDEX IF EXISTS ix_supplier_places_location_geography")
    op.execute("DROP EXTENSION IF EXISTS postgis CASCADE")
    op.execute("CREATE SCHEMA IF NOT EXISTS extensions")
    op.execute("CREATE EXTENSION postgis WITH SCHEMA extensions")
    _create_spatial_index("extensions")

    for table_name in BACKEND_ONLY_TABLES:
        op.execute(f"ALTER TABLE IF EXISTS {table_name} ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_supplier_places_location_geography")
    op.execute("DROP EXTENSION IF EXISTS postgis CASCADE")
    op.execute("CREATE EXTENSION postgis WITH SCHEMA public")
    _create_spatial_index("public")

    for table_name in BACKEND_ONLY_TABLES:
        op.execute(f"ALTER TABLE IF EXISTS {table_name} DISABLE ROW LEVEL SECURITY")
