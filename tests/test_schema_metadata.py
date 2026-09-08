from app.core.database import Base
import app.models  # noqa: F401


def test_agentic_schema_tables_are_clean() -> None:
    assert sorted(Base.metadata.tables) == [
        "audit_logs",
        "buyers",
        "conversation_state",
        "email_campaign_recipients",
        "email_campaigns",
        "email_delivery_events",
        "in_app_notifications",
        "inquiries",
        "inquiry_attachments",
        "inquiry_supplier_routes",
        "message_logs",
        "outbound_message_outbox",
        "product_schema_releases",
        "product_specification_fields",
        "product_specification_resources",
        "product_specification_versions",
        "product_specifications",
        "quotes",
        "supplier_capability_variants",
        "supplier_credit_transactions",
        "supplier_payment_transactions",
        "supplier_places",
        "supplier_product_offerings",
        "supplier_promotions",
        "suppliers",
        "support_messages",
        "support_requests",
        "system_settings",
        "users",
        "waitlist",
        "whatsapp_routing_rules",
    ]


def test_message_logs_use_whatsapp_shell_columns() -> None:
    columns = set(Base.metadata.tables["message_logs"].columns.keys())

    assert {"whatsapp_message_id", "phone", "direction", "raw_payload", "text", "processed"} <= columns
    assert "provider_message_id" not in columns
    assert "body_text" not in columns


def test_conversation_state_uses_agentic_state_column() -> None:
    columns = set(Base.metadata.tables["conversation_state"].columns.keys())

    assert {"user_id", "active_inquiry_id", "current_state", "last_intent", "metadata_json"} <= columns
    assert "active_quote_id" not in columns
