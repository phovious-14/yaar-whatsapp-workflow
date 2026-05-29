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

    # Local Docker defaults; override in `.env` for different ports or credentials.
    database_url: str = "postgresql+asyncpg://yaar:yaar@localhost:5432/yaar_whatsapp"
    sync_database_url: str = "postgresql://yaar:yaar@localhost:5432/yaar_whatsapp"
    redis_url: str = "redis://localhost:6379/0"

    # Gemini is the AI provider for extraction, quote parsing, image, and audio workflows.
    gemini_api_key: str = "replace-me"
    gemini_model: str = "gemini-2.5-flash"
    gemini_vision_model: str = "gemini-2.5-flash"
    gemini_audio_model: str = "gemini-2.5-flash"

    # WhatsApp Business Cloud API credentials from Meta.
    whatsapp_verify_token: str = "replace-me"
    whatsapp_access_token: str = "replace-me"
    whatsapp_phone_number_id: str = "replace-me"
    whatsapp_business_account_id: str = "replace-me"
    whatsapp_api_version: str = "v20.0"

    # Product and operations behavior knobs.
    default_country_code: str = "91"
    default_buyer_language: str = "en"
    quote_expiry_minutes: int = 180
    supplier_fanout_limit: int = 8
    supplier_delivery_max_retries: int = 3
    supplier_max_open_requests: int = 3
    duplicate_inquiry_window_minutes: int = 30
    quote_forwarding_mode: str = "automatic"
    supplier_identity_mode: str = "masked"


@lru_cache
def get_settings() -> Settings:
    # Cache settings so every import does not re-read `.env`.
    return Settings()


settings = get_settings()
