"""add supplier product offerings

Revision ID: 20260823_0001
Revises: 20260822_0001
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql
from datetime import UTC, datetime
from uuid import uuid4


revision = "20260823_0001"
down_revision = "20260822_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "supplier_product_offerings",
        sa.Column("supplier_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("catalog_product_id", sa.String(length=120), nullable=False),
        sa.Column("product_specification_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("product_key", sa.String(length=120), nullable=False),
        sa.Column("product_name", sa.String(length=180), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=True),
        sa.Column("capabilities_json", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["product_specification_id"], ["product_specifications.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("supplier_id", "catalog_product_id", name="uq_supplier_catalog_product"),
    )
    op.create_index(
        "ix_supplier_product_offerings_supplier_id",
        "supplier_product_offerings",
        ["supplier_id"],
    )
    op.create_index(
        "ix_supplier_product_offerings_catalog_product_id",
        "supplier_product_offerings",
        ["catalog_product_id"],
    )
    op.create_index(
        "ix_supplier_product_offerings_product_specification_id",
        "supplier_product_offerings",
        ["product_specification_id"],
    )
    op.create_index(
        "ix_supplier_product_offerings_product_key",
        "supplier_product_offerings",
        ["product_key"],
    )
    op.create_index(
        "ix_supplier_product_offerings_is_active",
        "supplier_product_offerings",
        ["is_active"],
    )

    from app.services.fastener_catalog import FASTENER_PRODUCTS_BY_ID

    bind = op.get_bind()
    specifications = {
        row["product_key"]: row
        for row in bind.execute(
            sa.text(
                "SELECT id, product_key, published_version FROM product_specifications"
            )
        ).mappings()
    }
    now = datetime.now(UTC)
    suppliers = bind.execute(
        sa.text("SELECT id, metadata_json FROM suppliers")
    ).mappings()
    for supplier in suppliers:
        metadata = supplier["metadata_json"] or {}
        for product_id in dict.fromkeys(metadata.get("product_ids") or []):
            definition = FASTENER_PRODUCTS_BY_ID.get(product_id)
            if not definition:
                continue
            product_key = definition["specification_key"]
            specification = specifications.get(product_key)
            bind.execute(
                sa.text(
                    "INSERT INTO supplier_product_offerings "
                    "(id, supplier_id, catalog_product_id, product_specification_id, product_key, "
                    "product_name, schema_version, capabilities_json, is_active, notes, created_at, updated_at) "
                    "VALUES (:id, :supplier_id, :catalog_product_id, :product_specification_id, :product_key, "
                    ":product_name, :schema_version, CAST(:capabilities_json AS jsonb), true, NULL, :created_at, :updated_at)"
                ),
                {
                    "id": str(uuid4()),
                    "supplier_id": str(supplier["id"]),
                    "catalog_product_id": product_id,
                    "product_specification_id": str(specification["id"]) if specification else None,
                    "product_key": product_key,
                    "product_name": definition["name"],
                    "schema_version": specification["published_version"] if specification else None,
                    "capabilities_json": "{}",
                    "created_at": now,
                    "updated_at": now,
                },
            )


def downgrade() -> None:
    op.drop_table("supplier_product_offerings")
