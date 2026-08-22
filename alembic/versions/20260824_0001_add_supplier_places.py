"""add canonical supplier places

Revision ID: 20260824_0001
Revises: 20260823_0001
Create Date: 2026-08-24 00:01:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "20260824_0001"
down_revision: Union[str, Sequence[str], None] = "20260823_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "supplier_places",
        sa.Column("supplier_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("provider", sa.String(length=40), nullable=False),
        sa.Column("provider_place_id", sa.String(length=255), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("maps_url", sa.Text(), nullable=True),
        sa.Column("display_name", sa.String(length=240), nullable=True),
        sa.Column("formatted_address", sa.Text(), nullable=True),
        sa.Column("area", sa.String(length=180), nullable=True),
        sa.Column("city", sa.String(length=180), nullable=True),
        sa.Column("state", sa.String(length=180), nullable=True),
        sa.Column("postal_code", sa.String(length=24), nullable=True),
        sa.Column("country_code", sa.String(length=8), nullable=True),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("service_radius_km", sa.Float(), nullable=False),
        sa.Column("is_primary", sa.Boolean(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("supplier_id"),
    )
    op.create_index(op.f("ix_supplier_places_area"), "supplier_places", ["area"])
    op.create_index(op.f("ix_supplier_places_city"), "supplier_places", ["city"])
    op.create_index(op.f("ix_supplier_places_is_active"), "supplier_places", ["is_active"])
    op.create_index(op.f("ix_supplier_places_is_primary"), "supplier_places", ["is_primary"])
    op.create_index(op.f("ix_supplier_places_postal_code"), "supplier_places", ["postal_code"])
    op.create_index(op.f("ix_supplier_places_provider_place_id"), "supplier_places", ["provider_place_id"])
    op.create_index(op.f("ix_supplier_places_supplier_id"), "supplier_places", ["supplier_id"], unique=True)

    op.execute(
        """
        INSERT INTO supplier_places (
            id, supplier_id, provider, maps_url, display_name, formatted_address,
            city, latitude, longitude, service_radius_km, is_primary, is_active,
            metadata_json, created_at, updated_at
        )
        SELECT
            gen_random_uuid(), s.id, 'legacy',
            'https://www.google.com/maps/search/?api=1&query=' ||
                (s.metadata_json->'gps'->>'latitude') || ',' ||
                (s.metadata_json->'gps'->>'longitude'),
            s.shop_name, s.location, s.location,
            (s.metadata_json->'gps'->>'latitude')::double precision,
            (s.metadata_json->'gps'->>'longitude')::double precision,
            COALESCE((s.metadata_json->>'service_radius_km')::double precision, 50),
            true, s.is_active, '{}'::jsonb, NOW(), NOW()
        FROM suppliers s
        WHERE s.metadata_json->'gps'->>'latitude' IS NOT NULL
          AND s.metadata_json->'gps'->>'longitude' IS NOT NULL
        """
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_supplier_places_supplier_id"), table_name="supplier_places")
    op.drop_index(op.f("ix_supplier_places_provider_place_id"), table_name="supplier_places")
    op.drop_index(op.f("ix_supplier_places_postal_code"), table_name="supplier_places")
    op.drop_index(op.f("ix_supplier_places_is_primary"), table_name="supplier_places")
    op.drop_index(op.f("ix_supplier_places_is_active"), table_name="supplier_places")
    op.drop_index(op.f("ix_supplier_places_city"), table_name="supplier_places")
    op.drop_index(op.f("ix_supplier_places_area"), table_name="supplier_places")
    op.drop_table("supplier_places")
