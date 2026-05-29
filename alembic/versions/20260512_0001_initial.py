"""initial schema

Revision ID: 20260512_0001
Revises:
Create Date: 2026-05-12
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20260512_0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("phone_e164", sa.String(length=24), nullable=False),
        sa.Column("display_name", sa.String(length=160), nullable=True),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column("preferred_language", sa.String(length=16), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("phone_e164"),
    )
    op.create_index(op.f("ix_users_phone_e164"), "users", ["phone_e164"])
    op.create_index(op.f("ix_users_role"), "users", ["role"])

    op.create_table(
        "buyers",
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("buyer_type", sa.String(length=24), nullable=False),
        sa.Column("business_name", sa.String(length=180), nullable=True),
        sa.Column("contact_person_name", sa.String(length=180), nullable=True),
        sa.Column("default_location", sa.String(length=180), nullable=True),
        sa.Column("gstin", sa.String(length=32), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
    )
    op.create_index(op.f("ix_buyers_buyer_type"), "buyers", ["buyer_type"])
    op.create_index(op.f("ix_buyers_user_id"), "buyers", ["user_id"])

    op.create_table(
        "suppliers",
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("business_name", sa.String(length=180), nullable=False),
        sa.Column("location", sa.String(length=180), nullable=True),
        sa.Column("service_radius_km", sa.Integer(), nullable=True),
        sa.Column("rating", sa.Float(), nullable=False),
        sa.Column("average_response_minutes", sa.Float(), nullable=True),
        sa.Column("fulfillment_score", sa.Float(), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("is_verified", sa.Boolean(), nullable=False),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
    )
    op.create_index(op.f("ix_suppliers_business_name"), "suppliers", ["business_name"])
    op.create_index(op.f("ix_suppliers_location"), "suppliers", ["location"])
    op.create_index(op.f("ix_suppliers_user_id"), "suppliers", ["user_id"])

    op.create_table(
        "products",
        sa.Column("canonical_name", sa.String(length=180), nullable=False),
        sa.Column("aliases", sa.Text(), nullable=True),
        sa.Column("category", sa.String(length=120), nullable=True),
        sa.Column("material", sa.String(length=120), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("canonical_name"),
    )
    op.create_index(op.f("ix_products_canonical_name"), "products", ["canonical_name"])
    op.create_index(op.f("ix_products_category"), "products", ["category"])
    op.create_index(op.f("ix_products_material"), "products", ["material"])

    op.create_table(
        "supplier_categories",
        sa.Column("supplier_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("category", sa.String(length=120), nullable=False),
        sa.Column("material", sa.String(length=120), nullable=True),
        sa.Column("city", sa.String(length=120), nullable=True),
        sa.Column("is_priority", sa.Boolean(), nullable=False),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("supplier_id", "category", "material", name="uq_supplier_category_material"),
    )
    op.create_index(op.f("ix_supplier_categories_category"), "supplier_categories", ["category"])
    op.create_index(op.f("ix_supplier_categories_city"), "supplier_categories", ["city"])
    op.create_index(op.f("ix_supplier_categories_material"), "supplier_categories", ["material"])
    op.create_index(op.f("ix_supplier_categories_supplier_id"), "supplier_categories", ["supplier_id"])

    op.create_table(
        "conversations",
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("whatsapp_phone", sa.String(length=24), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column("state", sa.String(length=80), nullable=False),
        sa.Column("active_inquiry_id", sa.String(length=80), nullable=True),
        sa.Column("active_quote_id", sa.String(length=80), nullable=True),
        sa.Column("language", sa.String(length=16), nullable=False),
        sa.Column("last_intent", sa.String(length=80), nullable=True),
        sa.Column("last_message_text", sa.Text(), nullable=True),
        sa.Column("memory_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_conversations_active_inquiry_id"), "conversations", ["active_inquiry_id"])
    op.create_index(op.f("ix_conversations_active_quote_id"), "conversations", ["active_quote_id"])
    op.create_index(op.f("ix_conversations_role"), "conversations", ["role"])
    op.create_index(op.f("ix_conversations_state"), "conversations", ["state"])
    op.create_index(op.f("ix_conversations_user_id"), "conversations", ["user_id"])
    op.create_index(op.f("ix_conversations_whatsapp_phone"), "conversations", ["whatsapp_phone"])

    op.create_table(
        "inquiries",
        sa.Column("buyer_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("raw_text", sa.Text(), nullable=False),
        sa.Column("normalized_text", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("product_type", sa.String(length=180), nullable=True),
        sa.Column("specification", sa.String(length=240), nullable=True),
        sa.Column("material", sa.String(length=120), nullable=True),
        sa.Column("quantity", sa.Integer(), nullable=True),
        sa.Column("unit", sa.String(length=40), nullable=True),
        sa.Column("urgency", sa.String(length=80), nullable=True),
        sa.Column("location", sa.String(length=180), nullable=True),
        sa.Column("extraction_confidence", sa.Float(), nullable=True),
        sa.Column("duplicate_of_inquiry_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("clarification_question", sa.Text(), nullable=True),
        sa.Column("extracted_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["buyer_id"], ["buyers.id"]),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"]),
        sa.ForeignKeyConstraint(["duplicate_of_inquiry_id"], ["inquiries.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_inquiries_buyer_id"), "inquiries", ["buyer_id"])
    op.create_index(op.f("ix_inquiries_conversation_id"), "inquiries", ["conversation_id"])
    op.create_index(op.f("ix_inquiries_expires_at"), "inquiries", ["expires_at"])
    op.create_index(op.f("ix_inquiries_location"), "inquiries", ["location"])
    op.create_index(op.f("ix_inquiries_material"), "inquiries", ["material"])
    op.create_index(op.f("ix_inquiries_product_type"), "inquiries", ["product_type"])
    op.create_index(op.f("ix_inquiries_status"), "inquiries", ["status"])
    op.create_index(op.f("ix_inquiries_urgency"), "inquiries", ["urgency"])

    op.create_table(
        "quotes",
        sa.Column("inquiry_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("supplier_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("price_per_unit", sa.Numeric(12, 2), nullable=True),
        sa.Column("total_price", sa.Numeric(12, 2), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("stock_available", sa.Boolean(), nullable=True),
        sa.Column("available_quantity", sa.Integer(), nullable=True),
        sa.Column("eta_hours", sa.Integer(), nullable=True),
        sa.Column("minimum_order_quantity", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("parse_confidence", sa.Float(), nullable=True),
        sa.Column("supplier_score", sa.Float(), nullable=True),
        sa.Column("parsed_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"]),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_quotes_expires_at"), "quotes", ["expires_at"])
    op.create_index(op.f("ix_quotes_inquiry_id"), "quotes", ["inquiry_id"])
    op.create_index(op.f("ix_quotes_status"), "quotes", ["status"])
    op.create_index(op.f("ix_quotes_supplier_id"), "quotes", ["supplier_id"])

    op.create_table(
        "message_logs",
        sa.Column("direction", sa.String(length=20), nullable=False),
        sa.Column("provider", sa.String(length=40), nullable=False),
        sa.Column("provider_message_id", sa.String(length=120), nullable=True),
        sa.Column("provider_status", sa.String(length=40), nullable=False),
        sa.Column("from_phone", sa.String(length=24), nullable=True),
        sa.Column("to_phone", sa.String(length=24), nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("conversation_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("inquiry_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("quote_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("message_type", sa.String(length=40), nullable=False),
        sa.Column("body_text", sa.Text(), nullable=True),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"]),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"]),
        sa.ForeignKeyConstraint(["quote_id"], ["quotes.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider_message_id"),
    )
    op.create_index(op.f("ix_message_logs_conversation_id"), "message_logs", ["conversation_id"])
    op.create_index(op.f("ix_message_logs_direction"), "message_logs", ["direction"])
    op.create_index(op.f("ix_message_logs_from_phone"), "message_logs", ["from_phone"])
    op.create_index(op.f("ix_message_logs_inquiry_id"), "message_logs", ["inquiry_id"])
    op.create_index(op.f("ix_message_logs_provider_message_id"), "message_logs", ["provider_message_id"])
    op.create_index(op.f("ix_message_logs_quote_id"), "message_logs", ["quote_id"])
    op.create_index(op.f("ix_message_logs_to_phone"), "message_logs", ["to_phone"])
    op.create_index(op.f("ix_message_logs_user_id"), "message_logs", ["user_id"])

    op.create_table(
        "audit_logs",
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("entity_type", sa.String(length=80), nullable=False),
        sa.Column("entity_id", sa.String(length=80), nullable=True),
        sa.Column("event_name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_audit_logs_actor_user_id"), "audit_logs", ["actor_user_id"])
    op.create_index(op.f("ix_audit_logs_entity_id"), "audit_logs", ["entity_id"])
    op.create_index(op.f("ix_audit_logs_entity_type"), "audit_logs", ["entity_type"])
    op.create_index(op.f("ix_audit_logs_event_name"), "audit_logs", ["event_name"])


def downgrade() -> None:
    op.drop_table("audit_logs")
    op.drop_table("message_logs")
    op.drop_table("quotes")
    op.drop_table("inquiries")
    op.drop_table("conversations")
    op.drop_table("supplier_categories")
    op.drop_table("products")
    op.drop_table("suppliers")
    op.drop_table("buyers")
    op.drop_table("users")
