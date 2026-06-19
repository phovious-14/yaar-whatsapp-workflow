from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Load local `.env` values while keeping defaults safe for import-only tests.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Application metadata and route prefix.
    app_name: str = "Yaar WhatsApp Workflow"
    app_env: str = "local"
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"

    # Admin Panel Settings
    admin_username: str = "admin"
    admin_password: str = "change-me-in-env"
    secret_key: str = "yaar-admin-session-secret-key-change-me-in-env"


    # Local Docker defaults; override in `.env` for different ports or credentials.
    database_url: str = "postgresql+asyncpg://yaar:yaar@localhost:5432/yaar_whatsapp"
    sync_database_url: str = "postgresql://yaar:yaar@localhost:5432/yaar_whatsapp"
    redis_url: str = "redis://localhost:6379/0"

    # WhatsApp Business Cloud API credentials from Meta.
    whatsapp_verify_token: str = "replace-me"
    whatsapp_access_token: str = "replace-me"
    whatsapp_app_secret: str = ""
    whatsapp_phone_number_id: str = "replace-me"
    whatsapp_business_account_id: str = "replace-me"
    whatsapp_api_version: str = "v20.0"

    # PayU merchant credentials and settings.
    payu_merchant_key: str = ""
    payu_merchant_salt: str = ""
    payu_sandbox: bool = True

    # Local Docker defaults; override in `.env` for different ports or credentials.
    default_country_code: str = "91"
    default_buyer_language: str = "en"

    # Agentic workflow can be rolled out behind a flag while transport stays stable.
    agentic_workflow_enabled: bool = False
    llm_provider: str = "gemini"
    gemini_api_key: str = "replace-me"
    gemini_model: str = "gemini-2.5-flash"

    # Agent loop guardrails keep one WhatsApp message from running forever.
    max_steps_per_message: int = 5
    max_supplier_followups: int = 2
    max_suppliers_per_inquiry: int = 8
    urgent_inquiry_timeout_minutes: int = 30
    normal_inquiry_timeout_minutes: int = 180

    # Google Cloud deployment settings. Local defaults keep wrappers in no-op mode.
    gcp_project_id: str = ""
    gcp_region: str = "asia-south1"
    cloud_run_service_name: str = "yaar-backend"
    cloud_run_base_url: str = ""
    use_pubsub: bool = False
    use_cloud_tasks: bool = False
    use_vertex_ai: bool = False
    pubsub_whatsapp_inbound_topic: str = "whatsapp-inbound-events"
    pubsub_agent_workflow_topic: str = "agent-workflow-events"
    pubsub_supplier_reply_topic: str = "supplier-reply-events"
    cloud_tasks_location: str = "asia-south1"
    supplier_followup_queue: str = "supplier-followup-queue"
    inquiry_expiry_queue: str = "inquiry-expiry-queue"
    cloud_tasks_oidc_service_account: str = ""
    cloud_storage_bucket: str = ""
    vertex_ai_location: str = "asia-south1"
    cloud_sql_instance_connection_name: str = ""


@lru_cache
def get_settings() -> Settings:
    # Cache settings so every import does not re-read `.env`.
    s = Settings()
    if s.cloud_sql_instance_connection_name:
        from sqlalchemy.engine.url import make_url
        try:
            url = make_url(s.database_url)
            s.database_url = str(url.set(
                host="",
                query={**url.query, "host": f"/cloudsql/{s.cloud_sql_instance_connection_name}"}
            ))
        except Exception:
            pass
        try:
            url_sync = make_url(s.sync_database_url)
            s.sync_database_url = str(url_sync.set(
                host="",
                query={**url_sync.query, "host": f"/cloudsql/{s.cloud_sql_instance_connection_name}"}
            ))
        except Exception:
            pass

    if s.use_vertex_ai and s.gcp_project_id and not s.gemini_model.startswith("projects/"):
        loc = s.vertex_ai_location or "asia-south1"
        s.gemini_model = f"projects/{s.gcp_project_id}/locations/{loc}/publishers/google/models/{s.gemini_model}"

    return s


settings = get_settings()

