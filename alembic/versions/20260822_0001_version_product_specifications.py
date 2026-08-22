"""version product specifications and external references

Revision ID: 20260822_0001
Revises: 20260821_0001
"""

from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision = "20260822_0001"
down_revision = "20260821_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "product_specifications",
        sa.Column("status", sa.String(length=24), server_default="published", nullable=False),
    )
    op.add_column(
        "product_specifications",
        sa.Column("published_version", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column("product_specifications", sa.Column("draft_version", sa.Integer(), nullable=True))
    op.add_column("product_specifications", sa.Column("published_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_product_specifications_status", "product_specifications", ["status"])

    op.create_table(
        "product_specification_versions",
        sa.Column("product_specification_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="draft", nullable=False),
        sa.Column("product_name", sa.String(length=180), nullable=False),
        sa.Column("aliases", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("source_summary", sa.Text(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("published_by", sa.String(length=160), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["product_specification_id"], ["product_specifications.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("product_specification_id", "version_number", name="uq_product_spec_version"),
    )
    op.create_index(
        "ix_product_specification_versions_product_specification_id",
        "product_specification_versions",
        ["product_specification_id"],
    )
    op.create_index("ix_product_specification_versions_status", "product_specification_versions", ["status"])

    op.create_table(
        "product_specification_fields",
        sa.Column("version_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("field_key", sa.String(length=80), nullable=False),
        sa.Column("label", sa.String(length=160), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("requirement_level", sa.String(length=24), server_default="required", nullable=False),
        sa.Column("display_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("input_type", sa.String(length=32), server_default="text", nullable=False),
        sa.Column("unit_type", sa.String(length=80), nullable=True),
        sa.Column("options_json", postgresql.JSONB(astext_type=sa.Text()), server_default="[]", nullable=False),
        sa.Column("aliases_json", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("validation_json", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("condition_json", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.Column("allow_custom", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("allow_unknown", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("asked_from", sa.String(length=24), server_default="buyer", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["version_id"], ["product_specification_versions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("version_id", "field_key", name="uq_product_spec_version_field"),
    )
    op.create_index("ix_product_specification_fields_version_id", "product_specification_fields", ["version_id"])

    op.create_table(
        "product_specification_resources",
        sa.Column("product_specification_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("version_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("source_type", sa.String(length=24), nullable=False),
        sa.Column("file_name", sa.String(length=255), nullable=True),
        sa.Column("mime_type", sa.String(length=120), nullable=True),
        sa.Column("source_url", sa.Text(), nullable=True),
        sa.Column("content_sha256", sa.String(length=64), nullable=False),
        sa.Column("extracted_text", sa.Text(), nullable=False),
        sa.Column("parse_status", sa.String(length=24), server_default="ready", nullable=False),
        sa.Column("parse_error", sa.Text(), nullable=True),
        sa.Column("uploaded_by", sa.String(length=160), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["product_specification_id"], ["product_specifications.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["version_id"], ["product_specification_versions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_product_specification_resources_product_specification_id",
        "product_specification_resources",
        ["product_specification_id"],
    )
    op.create_index("ix_product_specification_resources_version_id", "product_specification_resources", ["version_id"])
    op.create_index("ix_product_specification_resources_content_sha256", "product_specification_resources", ["content_sha256"])
    op.create_index("ix_product_specification_resources_parse_status", "product_specification_resources", ["parse_status"])

    bind = op.get_bind()
    now = datetime.now(UTC)
    rows = bind.execute(
        sa.text(
            "SELECT id, product_name, aliases, required_fields, optional_fields, fields "
            "FROM product_specifications"
        )
    ).mappings()
    for row in rows:
        version_id = str(uuid4())
        bind.execute(
            sa.text(
                "INSERT INTO product_specification_versions "
                "(id, product_specification_id, version_number, status, product_name, aliases, "
                "source_summary, published_at, published_by, created_at, updated_at) "
                "VALUES (:id, :spec_id, 1, 'published', :name, CAST(:aliases AS jsonb), "
                ":summary, :published_at, :published_by, :created_at, :updated_at)"
            ),
            {
                "id": version_id,
                "spec_id": str(row["id"]),
                "name": row["product_name"],
                "aliases": __import__("json").dumps(row["aliases"] or []),
                "summary": "Backfilled from the legacy product specification catalog.",
                "published_at": now,
                "published_by": "migration",
                "created_at": now,
                "updated_at": now,
            },
        )
        required = set(row["required_fields"] or [])
        optional = set(row["optional_fields"] or [])
        definitions = {field.get("key"): field for field in (row["fields"] or []) if field.get("key")}
        ordered_keys = list(dict.fromkeys([*(row["required_fields"] or []), *(row["optional_fields"] or []), *definitions]))
        for order, field_key in enumerate(ordered_keys):
            definition = definitions.get(field_key, {})
            requirement = "required" if field_key in required else "optional" if field_key in optional else "optional"
            bind.execute(
                sa.text(
                    "INSERT INTO product_specification_fields "
                    "(id, version_id, field_key, label, question, requirement_level, display_order, "
                    "input_type, unit_type, options_json, aliases_json, validation_json, condition_json, "
                    "allow_custom, allow_unknown, asked_from, is_active, created_at, updated_at) "
                    "VALUES (:id, :version_id, :field_key, :label, :question, :requirement, :display_order, "
                    ":input_type, :unit_type, CAST(:options AS jsonb), CAST(:aliases AS jsonb), "
                    "CAST(:validation AS jsonb), CAST(:condition AS jsonb), :allow_custom, :allow_unknown, "
                    "'buyer', true, :created_at, :updated_at)"
                ),
                {
                    "id": str(uuid4()),
                    "version_id": version_id,
                    "field_key": field_key,
                    "label": definition.get("label") or field_key.replace("_", " ").title(),
                    "question": definition.get("question") or f"What {field_key.replace('_', ' ')} do you need?",
                    "requirement": requirement,
                    "display_order": order,
                    "input_type": definition.get("input_type") or ("single_select" if definition.get("options") else "text"),
                    "unit_type": definition.get("unit_type"),
                    "options": __import__("json").dumps(definition.get("options") or []),
                    "aliases": __import__("json").dumps(definition.get("aliases") or {}),
                    "validation": __import__("json").dumps(definition.get("validation") or {}),
                    "condition": __import__("json").dumps(definition.get("condition") or {}),
                    "allow_custom": definition.get("allow_custom", True),
                    "allow_unknown": definition.get("allow_unknown", False),
                    "created_at": now,
                    "updated_at": now,
                },
            )
    bind.execute(sa.text("UPDATE product_specifications SET published_at = :now"), {"now": now})


def downgrade() -> None:
    op.drop_table("product_specification_resources")
    op.drop_table("product_specification_fields")
    op.drop_table("product_specification_versions")
    op.drop_index("ix_product_specifications_status", table_name="product_specifications")
    op.drop_column("product_specifications", "published_at")
    op.drop_column("product_specifications", "draft_version")
    op.drop_column("product_specifications", "published_version")
    op.drop_column("product_specifications", "status")
