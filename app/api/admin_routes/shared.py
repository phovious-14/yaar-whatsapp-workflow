"""Shared authentication and auditing dependencies for admin route modules."""

from datetime import UTC, datetime
import hashlib
import hmac
import json

from fastapi import HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.audit import AuditLog


def audit_admin(
    session: AsyncSession,
    event_name: str,
    entity_type: str,
    entity_id: str,
    metadata: dict | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=None,
            entity_type=entity_type,
            entity_id=entity_id,
            event_name=event_name,
            description="Admin console action",
            metadata_json={"actor": "admin", **(metadata or {})},
        )
    )


def sign_data(data: str, secret: str) -> str:
    signature = hmac.new(
        secret.encode("utf-8"),
        data.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{data}.{signature}"


def verify_signature(signed_data: str, secret: str) -> str | None:
    try:
        data, signature = signed_data.rsplit(".", 1)
        expected_signature = hmac.new(
            secret.encode("utf-8"),
            data.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if hmac.compare_digest(signature, expected_signature):
            return data
    except (AttributeError, ValueError):
        return None
    return None


def check_admin_auth(request: Request) -> bool:
    cookie = request.cookies.get("admin_session")
    if not cookie:
        raise HTTPException(status_code=401, detail="Unauthorized")

    verified = verify_signature(cookie, settings.secret_key)
    if not verified:
        raise HTTPException(status_code=401, detail="Unauthorized")

    try:
        data = json.loads(verified)
        expires_at = data.get("exp")
        if not expires_at or datetime.now(UTC).timestamp() > expires_at:
            raise HTTPException(status_code=401, detail="Session expired")

        if data.get("admin_authenticated") is True:
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                csrf_cookie = request.cookies.get("admin_csrf")
                csrf_header = request.headers.get("X-CSRF-Token")
                session_csrf = data.get("csrf")
                if (
                    not csrf_cookie
                    or not csrf_header
                    or not session_csrf
                    or not hmac.compare_digest(csrf_cookie, csrf_header)
                    or not hmac.compare_digest(csrf_cookie, session_csrf)
                ):
                    raise HTTPException(status_code=403, detail="Invalid CSRF token")
            return True
    except HTTPException:
        raise
    except (AttributeError, TypeError, ValueError, json.JSONDecodeError):
        pass

    raise HTTPException(status_code=401, detail="Unauthorized")


# Compatibility alias while the original admin module is split by domain.
_audit_admin = audit_admin
