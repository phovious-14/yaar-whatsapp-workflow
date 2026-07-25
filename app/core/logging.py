import logging
import re
from typing import Any

import structlog

from app.core.config import settings


_SECRET_PATTERN = re.compile(
    r"(?i)(postgres(?:ql)?(?:\+asyncpg)?://)[^\s]+|"
    r"(bearer\s+)[A-Za-z0-9._~+/=-]+"
)
_REDACT_KEYS = {
    "body",
    "body_text",
    "message",
    "payload",
    "payload_json",
    "raw",
    "raw_payload",
    "response",
}


def _sanitize(value: Any, key: str = "") -> Any:
    lowered = key.lower()
    if any(token in lowered for token in ("password", "secret", "access_token", "api_key")):
        return "[REDACTED]"
    if lowered in _REDACT_KEYS:
        return "[REDACTED]"
    if "phone" in lowered and isinstance(value, str):
        digits = "".join(char for char in value if char.isdigit())
        return f"***{digits[-4:]}" if digits else "[REDACTED]"
    if isinstance(value, str):
        return _SECRET_PATTERN.sub("[REDACTED]", value)
    if isinstance(value, dict):
        return {item_key: _sanitize(item_value, item_key) for item_key, item_value in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize(item) for item in value]
    return value


def redact_sensitive_data(_: Any, __: str, event_dict: dict[str, Any]) -> dict[str, Any]:
    if settings.log_pii:
        return event_dict
    return {key: _sanitize(value, key) for key, value in event_dict.items()}


def configure_logging() -> None:
    logging.basicConfig(level=settings.log_level)
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            redact_sensitive_data,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(settings.log_level)),
        cache_logger_on_first_use=True,
    )
