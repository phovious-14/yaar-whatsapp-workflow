"""agentic initial schema

Revision ID: 20260609_0001
Revises:
Create Date: 2026-06-09
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20260609_0001"
down_revision = None
branch_labels = None
depends_on = None


def timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def uuid_pk() -> sa.Column:
    return sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False)


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("phone", sa.String(length=24), nullable=False),
        sa.Column("name", sa.String(length=160), nullable=True),
        sa.Column("role", sa.String(length=24), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        uuid_pk(),
        *timestamps(),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("phone"),
    )
    op.create_index(op.f("ix_users_phone"), "users", ["phone"])
    op.create_index(op.f("ix_users_role"), "users", ["role"])

    op.create_table(
        "buyers",
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("business_name", sa.String(length=180), nullable=True),
        sa.Column("location", sa.String(length=180), nullable=True),
        sa.Column("industry_type", sa.String(length=120), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        uuid_pk(),
        *timestamps(),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
    )
    op.create_index(op.f("ix_buyers_industry_type"), "buyers", ["industry_type"])
    op.create_index(op.f("ix_buyers_location"), "buyers", ["location"])
    op.create_index(op.f("ix_buyers_user_id"), "buyers", ["user_id"])

    op.create_table(
        "suppliers",
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("shop_name", sa.String(length=180), nullable=False),
        sa.Column("location", sa.String(length=180), nullable=True),
        sa.Column("categories", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("products", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("materials", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("minimum_order_qty", sa.Integer(), nullable=True),
        sa.Column("delivery_available", sa.Boolean(), nullable=False),
        sa.Column("cities_served", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("response_score", sa.Float(), nullable=False),
        sa.Column("quote_quality_score", sa.Float(), nullable=False),
        sa.Column("conversion_score", sa.Float(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        uuid_pk(),
        *timestamps(),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id"),
    )
    op.create_index(op.f("ix_suppliers_is_active"), "suppliers", ["is_active"])
    op.create_index(op.f("ix_suppliers_location"), "suppliers", ["location"])
    op.create_index(op.f("ix_suppliers_shop_name"), "suppliers", ["shop_name"])
    op.create_index(op.f("ix_suppliers_user_id"), "suppliers", ["user_id"])

    op.create_table(
        "inquiries",
        sa.Column("buyer_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("raw_message", sa.Text(), nullable=False),
        sa.Column("structured_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("missing_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("location", sa.String(length=180), nullable=True),
        sa.Column("urgency", sa.String(length=80), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        uuid_pk(),
        *timestamps(),
        sa.ForeignKeyConstraint(["buyer_id"], ["buyers.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_inquiries_buyer_id"), "inquiries", ["buyer_id"])
    op.create_index(op.f("ix_inquiries_expires_at"), "inquiries", ["expires_at"])
    op.create_index(op.f("ix_inquiries_location"), "inquiries", ["location"])
    op.create_index(op.f("ix_inquiries_status"), "inquiries", ["status"])
    op.create_index(op.f("ix_inquiries_urgency"), "inquiries", ["urgency"])

    op.create_table(
        "conversation_state",
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("active_inquiry_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("current_state", sa.String(length=80), nullable=False),
        sa.Column("last_intent", sa.String(length=80), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        uuid_pk(),
        *timestamps(),
        sa.ForeignKeyConstraint(["active_inquiry_id"], ["inquiries.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_conversation_state_active_inquiry_id"), "conversation_state", ["active_inquiry_id"])
    op.create_index(op.f("ix_conversation_state_current_state"), "conversation_state", ["current_state"])
    op.create_index(op.f("ix_conversation_state_user_id"), "conversation_state", ["user_id"])

    op.create_table(
        "inquiry_supplier_routes",
        sa.Column("inquiry_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("supplier_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        uuid_pk(),
        *timestamps(),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"]),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_inquiry_supplier_routes_inquiry_id"), "inquiry_supplier_routes", ["inquiry_id"])
    op.create_index(op.f("ix_inquiry_supplier_routes_replied_at"), "inquiry_supplier_routes", ["replied_at"])
    op.create_index(op.f("ix_inquiry_supplier_routes_sent_at"), "inquiry_supplier_routes", ["sent_at"])
    op.create_index(op.f("ix_inquiry_supplier_routes_status"), "inquiry_supplier_routes", ["status"])
    op.create_index(op.f("ix_inquiry_supplier_routes_supplier_id"), "inquiry_supplier_routes", ["supplier_id"])

    op.create_table(
        "quotes",
        sa.Column("inquiry_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("supplier_id", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("raw_reply", sa.Text(), nullable=True),
        sa.Column("structured_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("price", sa.Numeric(12, 2), nullable=True),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("unit", sa.String(length=40), nullable=True),
        sa.Column("availability", sa.String(length=120), nullable=True),
        sa.Column("delivery_time", sa.String(length=160), nullable=True),
        sa.Column("minimum_order_qty", sa.Integer(), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        uuid_pk(),
        *timestamps(),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"]),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_quotes_availability"), "quotes", ["availability"])
    op.create_index(op.f("ix_quotes_inquiry_id"), "quotes", ["inquiry_id"])
    op.create_index(op.f("ix_quotes_supplier_id"), "quotes", ["supplier_id"])

    op.create_table(
        "message_logs",
        sa.Column("whatsapp_message_id", sa.String(length=160), nullable=True),
        sa.Column("phone", sa.String(length=24), nullable=True),
        sa.Column("direction", sa.String(length=20), nullable=False),
        sa.Column("role", sa.String(length=24), nullable=True),
        sa.Column("message_type", sa.String(length=40), nullable=False),
        sa.Column("raw_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("processed", sa.Boolean(), nullable=False),
        sa.Column("provider_status", sa.String(length=40), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("inquiry_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("quote_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        uuid_pk(),
        *timestamps(),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"]),
        sa.ForeignKeyConstraint(["quote_id"], ["quotes.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("whatsapp_message_id"),
    )
    op.create_index(op.f("ix_message_logs_direction"), "message_logs", ["direction"])
    op.create_index(op.f("ix_message_logs_inquiry_id"), "message_logs", ["inquiry_id"])
    op.create_index(op.f("ix_message_logs_phone"), "message_logs", ["phone"])
    op.create_index(op.f("ix_message_logs_processed"), "message_logs", ["processed"])
    op.create_index(op.f("ix_message_logs_quote_id"), "message_logs", ["quote_id"])
    op.create_index(op.f("ix_message_logs_role"), "message_logs", ["role"])
    op.create_index(op.f("ix_message_logs_user_id"), "message_logs", ["user_id"])
    op.create_index(op.f("ix_message_logs_whatsapp_message_id"), "message_logs", ["whatsapp_message_id"])

    op.create_table(
        "agent_runs",
        sa.Column("inquiry_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("action_name", sa.String(length=120), nullable=False),
        sa.Column("input_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("output_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        uuid_pk(),
        *timestamps(),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_agent_runs_action_name"), "agent_runs", ["action_name"])
    op.create_index(op.f("ix_agent_runs_completed_at"), "agent_runs", ["completed_at"])
    op.create_index(op.f("ix_agent_runs_inquiry_id"), "agent_runs", ["inquiry_id"])
    op.create_index(op.f("ix_agent_runs_started_at"), "agent_runs", ["started_at"])
    op.create_index(op.f("ix_agent_runs_status"), "agent_runs", ["status"])
    op.create_index(op.f("ix_agent_runs_user_id"), "agent_runs", ["user_id"])

    op.create_table(
        "scheduled_jobs",
        sa.Column("job_type", sa.String(length=80), nullable=False),
        sa.Column("inquiry_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("supplier_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=40), nullable=False),
        sa.Column("payload_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("retry_count", sa.Integer(), nullable=False),
        uuid_pk(),
        *timestamps(),
        sa.ForeignKeyConstraint(["inquiry_id"], ["inquiries.id"]),
        sa.ForeignKeyConstraint(["supplier_id"], ["suppliers.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_scheduled_jobs_inquiry_id"), "scheduled_jobs", ["inquiry_id"])
    op.create_index(op.f("ix_scheduled_jobs_job_type"), "scheduled_jobs", ["job_type"])
    op.create_index(op.f("ix_scheduled_jobs_run_at"), "scheduled_jobs", ["run_at"])
    op.create_index(op.f("ix_scheduled_jobs_status"), "scheduled_jobs", ["status"])
    op.create_index(op.f("ix_scheduled_jobs_supplier_id"), "scheduled_jobs", ["supplier_id"])

    op.create_table(
        "audit_logs",
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=False), nullable=True),
        sa.Column("entity_type", sa.String(length=80), nullable=False),
        sa.Column("entity_id", sa.String(length=80), nullable=True),
        sa.Column("event_name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("metadata_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        uuid_pk(),
        *timestamps(),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_audit_logs_actor_user_id"), "audit_logs", ["actor_user_id"])
    op.create_index(op.f("ix_audit_logs_entity_id"), "audit_logs", ["entity_id"])
    op.create_index(op.f("ix_audit_logs_entity_type"), "audit_logs", ["entity_type"])
    op.create_index(op.f("ix_audit_logs_event_name"), "audit_logs", ["event_name"])


def downgrade() -> None:
    op.drop_table("audit_logs")
    op.drop_table("scheduled_jobs")
    op.drop_table("agent_runs")
    op.drop_table("message_logs")
    op.drop_table("quotes")
    op.drop_table("inquiry_supplier_routes")
    op.drop_table("conversation_state")
    op.drop_table("inquiries")
    op.drop_table("suppliers")
    op.drop_table("buyers")
    op.drop_table("users")
