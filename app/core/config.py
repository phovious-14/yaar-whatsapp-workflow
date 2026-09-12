from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Load local `.env` values while keeping defaults safe for import-only tests.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Application metadata and route prefix.
    app_name: str = "Yaar WhatsApp Workflow"
    app_env: str = "local"
    api_v1_prefix: str = "/api/v1"
    log_level: str = "INFO"
    run_migrations_on_startup: bool = False

    # Admin Panel Settings
    admin_username: str = "admin"
    admin_password: str = "change-me-in-env"
    secret_key: str = "yaar-admin-session-secret-key-change-me-in-env"
    admin_login_max_attempts: int = 5
    admin_login_window_seconds: int = 900


    # Supabase PostgreSQL URLs in staging/production; local Docker defaults locally.
    database_url: str = "postgresql+asyncpg://yaar:yaar@localhost:5432/yaar_whatsapp"
    sync_database_url: str = "postgresql://yaar:yaar@localhost:5432/yaar_whatsapp"
    redis_url: str = "redis://localhost:6379/0"
    supabase_url: str = ""
    supabase_jwt_secret: str = ""
    mobile_auth_secret: str = "yaar-mobile-auth-secret-change-me-in-env"
    mobile_access_token_ttl_seconds: int = 900
    mobile_refresh_token_ttl_seconds: int = 2_592_000
    mobile_otp_ttl_seconds: int = 300
    mobile_otp_resend_seconds: int = 60
    mobile_otp_max_attempts: int = 5
    mobile_otp_template_name: str = "yaar_login_otp"
    mobile_otp_template_language: str = "en_US"
    mobile_otp_expiration_minutes: int = 5
    mobile_auth_debug_otp: bool = False
    # The mobile app owns transactional workflows. WhatsApp remains a narrow
    # authentication and alert surface that sends users back into the app.
    app_primary_channel: bool = False
    mobile_app_base_url: str = "https://www.yaar.buzz"
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_timeout_seconds: int = 15
    db_pool_recycle_seconds: int = 300

    # WhatsApp Business Cloud API credentials from Meta.
    whatsapp_verify_token: str = "replace-me"
    whatsapp_access_token: str = "replace-me"
    whatsapp_app_secret: str = ""
    whatsapp_phone_number_id: str = "replace-me"
    whatsapp_business_account_id: str = "replace-me"
    whatsapp_api_version: str = "v20.0"
    whatsapp_activity_template_name: str = "yaar_activity_update"
    whatsapp_activity_template_language: str = "en_US"
    whatsapp_window_reminder_minutes: int = 1380
    # Production ingress forwards database-managed test identities to this URL.
    staging_webhook_url: str = ""

    # PayU merchant credentials and settings.
    payu_merchant_key: str = ""
    payu_merchant_salt: str = ""
    payu_enabled: bool = False
    payu_sandbox: bool = True

    # Local Docker defaults; override in `.env` for different ports or credentials.
    default_country_code: str = "91"
    default_buyer_language: str = "en"

    # Agentic workflow can be rolled out behind a flag while transport stays stable.
    agentic_workflow_enabled: bool = False
    llm_provider: str = "gemini"
    gemini_api_key: str = "replace-me"
    gemini_model: str = "gemini-2.5-flash"
    google_places_api_key: str = ""

    # Sarvam handles Indic speech recognition and user-facing translation.
    # The key is injected from Secret Manager in managed environments.
    sarvam_enabled: bool = False
    sarvam_api_key: str = ""
    sarvam_base_url: str = "https://api.sarvam.ai"
    sarvam_stt_model: str = "saaras:v3"
    sarvam_stt_mode: str = "codemix"
    sarvam_translate_model: str = "mayura:v1"
    sarvam_translate_mode: str = "code-mixed"
    sarvam_translate_output_script: str = "roman"
    sarvam_timeout_seconds: float = 120.0
    sarvam_max_audio_bytes: int = 10_485_760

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
    production_backend_url: str = ""
    staging_runtime_service_account: str = ""
    production_runtime_service_account: str = ""
    use_pubsub: bool = False
    use_cloud_tasks: bool = False
    use_vertex_ai: bool = False
    pubsub_whatsapp_inbound_topic: str = "whatsapp-inbound-events"
    cloud_tasks_location: str = "asia-south1"
    supplier_followup_queue: str = "supplier-followup-queue"
    inquiry_expiry_queue: str = "inquiry-expiry-queue"
    whatsapp_window_queue: str = "whatsapp-window-queue"
    mobile_push_receipt_queue: str = "mobile-push-receipt-queue"
    mobile_push_queue: str = "mobile-push-queue"
    expo_access_token: str = ""
    email_campaign_queue: str = "email-campaign-queue"
    cloud_tasks_oidc_service_account: str = ""
    gcp_oidc_allowed_service_accounts: str = ""
    cloud_storage_bucket: str = ""
    vertex_ai_location: str = "asia-south1"
    max_webhook_body_bytes: int = 1_048_576
    max_media_bytes: int = 16_777_216
    log_pii: bool = False

    # Production waitlist email campaigns. Delivery remains disabled until the
    # provider and unsubscribe secrets are explicitly configured.
    email_campaigns_enabled: bool = False
    resend_api_key: str = ""
    resend_webhook_secret: str = ""
    email_unsubscribe_secret: str = ""
    email_from_name: str = "Yaar"
    email_from_address: str = "updates@yaar.buzz"
    email_reply_to: str = "krishn@yaar.buzz"
    email_public_base_url: str = "https://yaar.buzz"
    email_max_campaign_recipients: int = 5000
    privacy_policy_url: str = "https://www.yaar.buzz/privacy-policy"
    privacy_policy_version: str = "2026-07-28"

    @model_validator(mode="after")
    def validate_managed_environment(self) -> "Settings":
        if self.mobile_otp_expiration_minutes * 60 != self.mobile_otp_ttl_seconds:
            raise ValueError(
                "MOBILE_OTP_EXPIRATION_MINUTES must match MOBILE_OTP_TTL_SECONDS"
            )
        if self.app_env not in {"staging", "production"}:
            return self
        if self.app_primary_channel and not self.mobile_app_base_url.startswith("https://"):
            raise ValueError("MOBILE_APP_BASE_URL must use HTTPS in app-primary deployments")

        required = {
            "DATABASE_URL": self.database_url,
            "SYNC_DATABASE_URL": self.sync_database_url,
            "WHATSAPP_ACCESS_TOKEN": self.whatsapp_access_token,
            "WHATSAPP_VERIFY_TOKEN": self.whatsapp_verify_token,
            "WHATSAPP_APP_SECRET": self.whatsapp_app_secret,
            "WHATSAPP_PHONE_NUMBER_ID": self.whatsapp_phone_number_id,
            "ADMIN_USERNAME": self.admin_username,
            "ADMIN_PASSWORD": self.admin_password,
            "SECRET_KEY": self.secret_key,
            "GCP_PROJECT_ID": self.gcp_project_id,
            "CLOUD_RUN_BASE_URL": self.cloud_run_base_url,
            "CLOUD_TASKS_OIDC_SERVICE_ACCOUNT": self.cloud_tasks_oidc_service_account,
        }
        missing = [
            name
            for name, value in required.items()
            if not value or value in {"replace-me", "change-me-in-env"}
        ]
        if missing:
            raise ValueError(f"Missing managed-environment configuration: {', '.join(missing)}")
        if self.app_env == "staging" and not self.production_backend_url:
            raise ValueError("PRODUCTION_BACKEND_URL is required in staging")
        if self.app_env == "staging" and not self.production_runtime_service_account:
            raise ValueError("PRODUCTION_RUNTIME_SERVICE_ACCOUNT is required in staging")
        if self.app_env == "production" and not self.staging_runtime_service_account:
            raise ValueError("STAGING_RUNTIME_SERVICE_ACCOUNT is required in production")
        if self.app_env == "production" and not self.staging_webhook_url:
            raise ValueError("STAGING_WEBHOOK_URL is required in production")
        if self.sarvam_enabled and not self.sarvam_api_key:
            raise ValueError("SARVAM_API_KEY is required when SARVAM_ENABLED=true")
        if len(self.admin_password) < 16:
            raise ValueError("ADMIN_PASSWORD must be at least 16 characters in managed environments")
        if len(self.secret_key) < 32:
            raise ValueError("SECRET_KEY must be at least 32 characters in managed environments")
        if (
            len(self.mobile_auth_secret) < 32
            or "change-me" in self.mobile_auth_secret
            or "replace-" in self.mobile_auth_secret
        ):
            raise ValueError("MOBILE_AUTH_SECRET must be at least 32 characters in managed environments")
        if self.mobile_auth_debug_otp:
            raise ValueError("MOBILE_AUTH_DEBUG_OTP must be false in managed environments")
        if self.payu_enabled:
            if not self.payu_merchant_key or not self.payu_merchant_salt:
                raise ValueError("PayU is enabled but PAYU_MERCHANT_KEY/PAYU_MERCHANT_SALT are missing")
            if self.app_env == "production" and self.payu_sandbox:
                raise ValueError("PAYU_SANDBOX must be false when PayU is enabled in production")
        if self.email_campaigns_enabled:
            email_required = {
                "RESEND_API_KEY": self.resend_api_key,
                "RESEND_WEBHOOK_SECRET": self.resend_webhook_secret,
                "EMAIL_UNSUBSCRIBE_SECRET": self.email_unsubscribe_secret,
            }
            email_missing = [name for name, value in email_required.items() if not value]
            if email_missing:
                raise ValueError(
                    "Email campaigns are enabled but configuration is missing: "
                    + ", ".join(email_missing)
                )
            if self.app_env != "production":
                raise ValueError("Email campaigns may only be enabled in production")
            if len(self.email_unsubscribe_secret) < 32:
                raise ValueError("EMAIL_UNSUBSCRIBE_SECRET must be at least 32 characters")
        return self


@lru_cache
def get_settings() -> Settings:
    # Cache settings so every import does not re-read `.env`.
    s = Settings()
    if s.use_vertex_ai and s.gcp_project_id and not s.gemini_model.startswith("projects/"):
        loc = s.vertex_ai_location or "asia-south1"
        s.gemini_model = f"projects/{s.gcp_project_id}/locations/{loc}/publishers/google/models/{s.gemini_model}"

    return s


settings = get_settings()
