from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_session
from app.core.phone import phone_lookup_values
from app.models.user import Buyer, Supplier, User, UserRole
from app.services.mobile_auth import (
    MobileAuthError,
    create_otp,
    discard_otp,
    get_otp_context,
    issue_session,
    normalize_phone,
    revoke_session,
    rotate_session,
    verify_otp,
)
from app.services.whatsapp_client import WhatsAppClient


router = APIRouter()


class RequestOtpPayload(BaseModel):
    phone: str = Field(min_length=8, max_length=24)
    privacy_consent_accepted: bool = False


class VerifyOtpPayload(BaseModel):
    phone: str = Field(min_length=8, max_length=24)
    code: str = Field(pattern=r"^\d{6}$")
    # Kept for older app builds. New accounts are always buyers; supplier
    # access is resolved from an admin-created active supplier profile.
    role: Literal["buyer", "supplier"] = "buyer"
    name: str | None = Field(default=None, max_length=160)
    business_name: str | None = Field(default=None, max_length=180)
    privacy_consent_accepted: bool = False


class RefreshPayload(BaseModel):
    refresh_token: str = Field(min_length=32, max_length=512)


def _auth_error(error: MobileAuthError, status_code: int = 400) -> HTTPException:
    return HTTPException(status_code=status_code, detail=str(error))


def _user_dict(user: User, role_override: UserRole | None = None) -> dict:
    role = role_override or user.role
    role_value = role.value if hasattr(role, "value") else str(role)
    return {
        "id": user.id,
        "phone": user.phone_e164,
        "name": user.display_name,
        "role": role_value,
        "user_metadata": {
            "full_name": user.display_name,
            "name": user.display_name,
            "role": role_value,
        },
    }


async def _claims_for_user(session: AsyncSession, user_id: str) -> dict:
    user = await session.get(User, user_id)
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="Account is unavailable")
    role = await _login_role(session, user)
    return {
        "sub": user.id,
        "phone": user.phone_e164,
        "name": user.display_name,
        "role": role.value,
    }


async def _login_role(session: AsyncSession, user: User) -> UserRole:
    supplier = (
        await session.execute(select(Supplier).where(Supplier.user_id == user.id))
    ).scalar_one_or_none()
    if supplier:
        verification = (supplier.metadata_json or {}).get("verification_status")
        if supplier.is_active and verification == "approved":
            return UserRole.supplier
        if user.role in {UserRole.supplier, UserRole.both}:
            raise HTTPException(status_code=403, detail="Supplier access is not active. Contact Yaar support.")
    return UserRole.buyer


@router.post("/request-otp")
async def request_whatsapp_otp(
    payload: RequestOtpPayload,
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        phone = normalize_phone(payload.phone)
        lookup_values = phone_lookup_values(phone, settings.default_country_code)
        existing_user = (
            await session.execute(select(User).where(User.phone_e164.in_(lookup_values)))
        ).scalar_one_or_none()
        if existing_user and existing_user.phone != phone:
            existing_user.phone = phone
        if existing_user and not existing_user.is_active:
            raise HTTPException(status_code=403, detail="This Yaar account is inactive")
        account_role = (await _login_role(session, existing_user)).value if existing_user else UserRole.buyer.value
        client_ip = request.client.host if request.client else "unknown"
        otp, expires_in = await create_otp(
            phone,
            rate_scope=f"{client_ip}:{phone}",
            context={
                "user_id": existing_user.id if existing_user else None,
                "privacy_consent_accepted": payload.privacy_consent_accepted,
            },
        )
        debug_otp = otp if settings.app_env == "local" and settings.mobile_auth_debug_otp else None
        if not debug_otp:
            try:
                await WhatsAppClient().send_authentication_template(
                    phone,
                    otp,
                    settings.mobile_otp_template_name,
                    settings.mobile_otp_template_language,
                )
            except Exception:
                await discard_otp(phone)
                raise HTTPException(
                    status_code=502,
                    detail="WhatsApp could not deliver the code. Please try again.",
                )
        return {
            "phone": phone,
            "delivery": "whatsapp",
            "expires_in": expires_in,
            "account_role": account_role,
            **({"debug_otp": debug_otp} if debug_otp else {}),
        }
    except MobileAuthError as error:
        raise _auth_error(error)


@router.post("/verify-otp")
async def verify_whatsapp_otp(
    payload: VerifyOtpPayload,
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        phone = normalize_phone(payload.phone)
        user = (
            await session.execute(
                select(User).where(User.phone_e164.in_(phone_lookup_values(phone, settings.default_country_code)))
            )
        ).scalar_one_or_none()
        otp_context = await get_otp_context(phone)
        challenge_user_id = otp_context.get("user_id")
        if user is None and challenge_user_id:
            challenge_user = await session.get(User, challenge_user_id)
            if (
                challenge_user
                and normalize_phone(challenge_user.phone_e164) == phone
            ):
                user = challenge_user
        consent_accepted = (
            payload.privacy_consent_accepted
            or otp_context.get("privacy_consent_accepted") is True
        )
        if user is None and not consent_accepted:
            raise HTTPException(
                status_code=422,
                detail="Accept the Privacy Policy and Terms before creating your Yaar account",
            )
        await verify_otp(phone, payload.code)
    except MobileAuthError as error:
        raise _auth_error(error, status_code=401)

    if user is None:
        user = User(
            phone=phone,
            name=None,
            role=UserRole.buyer,
            privacy_consent_at=datetime.now(UTC),
            privacy_consent_source="mobile_whatsapp_otp",
            privacy_policy_version=settings.privacy_policy_version,
        )
        session.add(user)
        await session.flush()
    else:
        if not user.is_active:
            raise HTTPException(status_code=403, detail="This Yaar account is inactive")
        user.phone = phone
        user.name = user.name or payload.name or payload.business_name
        if consent_accepted and user.privacy_consent_at is None:
            user.privacy_consent_at = datetime.now(UTC)
            user.privacy_consent_source = "mobile_whatsapp_otp"
            user.privacy_policy_version = settings.privacy_policy_version

    role = await _login_role(session, user)
    if role == UserRole.buyer:
        if user.role in {UserRole.unknown, UserRole.buyer}:
            user.role = UserRole.buyer
        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
        if buyer is None:
            session.add(Buyer(user_id=user.id, business_name=payload.business_name, metadata_json={}))

    await session.commit()
    await session.refresh(user)
    user_payload = _user_dict(user, role_override=role)
    session_payload = await issue_session(
        {
            "sub": user.id,
            "phone": user.phone_e164,
            "name": user.display_name,
            "role": user_payload["role"],
        }
    )
    return {"session": {**session_payload, "user": user_payload}}


@router.post("/refresh")
async def refresh_mobile_session(
    payload: RefreshPayload,
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        rotated, stored_claims = await rotate_session(payload.refresh_token)
        try:
            claims = await _claims_for_user(session, stored_claims["sub"])
            stored_role = stored_claims.get("role")
        finally:
            # Replace the temporary rotation with claims refreshed from the database.
            await revoke_session(rotated["refresh_token"])
        current = await issue_session(claims)
        user = await session.get(User, claims["sub"])
        return {"session": {**current, "user": _user_dict(user, role_override=UserRole(claims["role"]))}}
    except MobileAuthError as error:
        raise _auth_error(error, status_code=401)


@router.post("/logout")
async def logout_mobile_session(payload: RefreshPayload) -> dict:
    try:
        await revoke_session(payload.refresh_token)
    except MobileAuthError:
        pass
    return {"signed_out": True}
