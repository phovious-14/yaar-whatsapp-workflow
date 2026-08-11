import base64
import hmac
import json
import secrets
import time
from hashlib import sha256
from typing import Any

from sqlalchemy import delete

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.phone import PhoneNormalizationError, normalize_phone as canonical_phone
from app.models.system_setting import SystemSetting


_local_store: dict[str, tuple[float, str]] = {}


class MobileAuthError(ValueError):
    pass


def normalize_phone(value: str) -> str:
    try:
        return canonical_phone(value, settings.default_country_code)
    except PhoneNormalizationError as error:
        raise MobileAuthError(str(error)) from error


def _secret() -> bytes:
    return settings.mobile_auth_secret.encode("utf-8")


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _encode_access_token(claims: dict[str, Any]) -> tuple[str, int]:
    now = int(time.time())
    expires_at = now + settings.mobile_access_token_ttl_seconds
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        **claims,
        "iss": "yaar-mobile",
        "typ": "access",
        "iat": now,
        "exp": expires_at,
    }
    header_part = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_part = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_part}.{payload_part}".encode("ascii")
    signature = hmac.new(_secret(), signing_input, sha256).digest()
    return f"{header_part}.{payload_part}.{_b64url_encode(signature)}", expires_at


def decode_access_token(token: str) -> dict[str, Any]:
    try:
        header_part, payload_part, signature_part = token.split(".")
        header = json.loads(_b64url_decode(header_part))
        if header.get("alg") != "HS256":
            raise MobileAuthError("Unsupported token algorithm")
        signing_input = f"{header_part}.{payload_part}".encode("ascii")
        expected = hmac.new(_secret(), signing_input, sha256).digest()
        if not hmac.compare_digest(expected, _b64url_decode(signature_part)):
            raise MobileAuthError("Invalid access token")
        payload = json.loads(_b64url_decode(payload_part))
        if payload.get("iss") != "yaar-mobile" or payload.get("typ") != "access":
            raise MobileAuthError("Invalid access token")
        if int(payload.get("exp") or 0) <= int(time.time()):
            raise MobileAuthError("Access token expired")
        if not payload.get("sub") or not payload.get("phone"):
            raise MobileAuthError("Invalid access token")
        return payload
    except MobileAuthError:
        raise
    except Exception as exc:
        raise MobileAuthError("Invalid access token") from exc


def _managed_store_enabled() -> bool:
    return settings.app_env in {"staging", "production"}


def _serialize_store_value(value: str, ttl_seconds: int) -> str:
    return json.dumps(
        {
            "value": value,
            "expires_at": time.time() + ttl_seconds,
        },
        separators=(",", ":"),
    )


def _deserialize_store_value(raw: str | None) -> tuple[str | None, bool]:
    if not raw:
        return None, False
    try:
        record = json.loads(raw)
        if float(record.get("expires_at") or 0) <= time.time():
            return None, True
        return str(record["value"]), False
    except (KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None, True


async def _store_get(key: str) -> str | None:
    if _managed_store_enabled():
        async with SessionLocal() as session:
            row = await session.get(SystemSetting, key)
            value, should_delete = _deserialize_store_value(row.value if row else None)
            if row and should_delete:
                await session.delete(row)
                await session.commit()
            return value
    stored = _local_store.get(key)
    if not stored:
        return None
    expires_at, value = stored
    if expires_at <= time.time():
        _local_store.pop(key, None)
        return None
    return value


async def _store_set(key: str, value: str, ttl_seconds: int) -> None:
    if _managed_store_enabled():
        serialized = _serialize_store_value(value, ttl_seconds)
        async with SessionLocal() as session:
            row = await session.get(SystemSetting, key)
            if row:
                row.value = serialized
            else:
                session.add(SystemSetting(key=key, value=serialized))
            await session.commit()
        return
    _local_store[key] = (time.time() + ttl_seconds, value)


async def _store_delete(key: str) -> None:
    if _managed_store_enabled():
        async with SessionLocal() as session:
            await session.execute(delete(SystemSetting).where(SystemSetting.key == key))
            await session.commit()
        return
    _local_store.pop(key, None)


def _otp_key(phone: str) -> str:
    return f"yaar:mobile:otp:{phone}"


def _otp_rate_key(scope: str) -> str:
    digest = sha256(scope.encode("utf-8")).hexdigest()
    return f"yaar:mobile:otp-rate:{digest}"


def _refresh_key(token: str) -> str:
    digest = sha256(token.encode("utf-8")).hexdigest()
    return f"yaar:mobile:refresh:{digest}"


def _hash_otp(phone: str, otp: str) -> str:
    return hmac.new(_secret(), f"{phone}:{otp}".encode("utf-8"), sha256).hexdigest()


async def create_otp(
    phone: str,
    rate_scope: str | None = None,
    context: dict[str, Any] | None = None,
) -> tuple[str, int]:
    if rate_scope:
        rate_key = _otp_rate_key(rate_scope)
        rate_raw = await _store_get(rate_key)
        rate = json.loads(rate_raw) if rate_raw else {"count": 0}
        if int(rate.get("count") or 0) >= 5:
            raise MobileAuthError("Too many code requests. Please try again in one hour")
        rate["count"] = int(rate.get("count") or 0) + 1
        await _store_set(rate_key, json.dumps(rate), 60 * 60)

    key = _otp_key(phone)
    existing_raw = await _store_get(key)
    if existing_raw:
        existing = json.loads(existing_raw)
        retry_after = int(existing.get("resend_after") or 0) - int(time.time())
        if retry_after > 0:
            raise MobileAuthError(f"Please wait {retry_after} seconds before requesting another code")

    otp = f"{secrets.randbelow(1_000_000):06d}"
    now = int(time.time())
    record = {
        "hash": _hash_otp(phone, otp),
        "attempts": 0,
        "resend_after": now + settings.mobile_otp_resend_seconds,
        "context": context or {},
    }
    await _store_set(key, json.dumps(record), settings.mobile_otp_ttl_seconds)
    return otp, settings.mobile_otp_ttl_seconds


async def get_otp_context(phone: str) -> dict[str, Any]:
    raw = await _store_get(_otp_key(phone))
    if not raw:
        return {}
    try:
        context = json.loads(raw).get("context")
        return context if isinstance(context, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


async def discard_otp(phone: str) -> None:
    await _store_delete(_otp_key(phone))


async def verify_otp(phone: str, otp: str) -> None:
    key = _otp_key(phone)
    raw = await _store_get(key)
    if not raw:
        raise MobileAuthError("This code has expired. Request a new WhatsApp code.")
    record = json.loads(raw)
    attempts = int(record.get("attempts") or 0)
    if attempts >= settings.mobile_otp_max_attempts:
        await _store_delete(key)
        raise MobileAuthError("Too many incorrect attempts. Request a new code.")
    if not hmac.compare_digest(record.get("hash") or "", _hash_otp(phone, otp)):
        record["attempts"] = attempts + 1
        await _store_set(key, json.dumps(record), settings.mobile_otp_ttl_seconds)
        raise MobileAuthError("Incorrect WhatsApp code")
    await _store_delete(key)


async def issue_session(user_claims: dict[str, Any]) -> dict[str, Any]:
    access_token, expires_at = _encode_access_token(user_claims)
    refresh_token = secrets.token_urlsafe(48)
    await _store_set(
        _refresh_key(refresh_token),
        json.dumps(user_claims),
        settings.mobile_refresh_token_ttl_seconds,
    )
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_at": expires_at,
        "token_type": "bearer",
    }


async def rotate_session(refresh_token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    key = _refresh_key(refresh_token)
    raw = await _store_get(key)
    if not raw:
        raise MobileAuthError("Session expired. Sign in again.")
    await _store_delete(key)
    claims = json.loads(raw)
    return await issue_session(claims), claims


async def revoke_session(refresh_token: str) -> None:
    await _store_delete(_refresh_key(refresh_token))
