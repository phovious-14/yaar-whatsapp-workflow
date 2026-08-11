import pytest

from app.services import mobile_auth


@pytest.fixture(autouse=True)
def clear_mobile_auth_store():
    mobile_auth._local_store.clear()
    yield
    mobile_auth._local_store.clear()


@pytest.mark.parametrize(
    "raw",
    ["9876543210", "09876543210", "+91 98765 43210", "919876543210"],
)
def test_phone_normalization_uses_whatsapp_digits_format(raw: str):
    assert mobile_auth.normalize_phone(raw) == "919876543210"


def test_mobile_access_token_rejects_tampering():
    token, _expires_at = mobile_auth._encode_access_token(
        {"sub": "user-1", "phone": "919876543210", "role": "buyer"}
    )
    claims = mobile_auth.decode_access_token(token)
    assert claims["sub"] == "user-1"
    assert claims["phone"] == "919876543210"

    header, payload, signature = token.split(".")
    replacement = "A" if signature[0] != "A" else "B"
    tampered = f"{header}.{payload}.{replacement}{signature[1:]}"
    with pytest.raises(mobile_auth.MobileAuthError, match="Invalid access token"):
        mobile_auth.decode_access_token(tampered)


@pytest.mark.asyncio
async def test_otp_is_single_use_and_attempt_limited():
    phone = "919876543210"
    otp, _expires_in = await mobile_auth.create_otp(phone)

    with pytest.raises(mobile_auth.MobileAuthError, match="Incorrect WhatsApp code"):
        await mobile_auth.verify_otp(phone, "000000" if otp != "000000" else "111111")

    await mobile_auth.verify_otp(phone, otp)
    with pytest.raises(mobile_auth.MobileAuthError, match="expired"):
        await mobile_auth.verify_otp(phone, otp)


@pytest.mark.asyncio
async def test_otp_preserves_server_verified_login_context():
    phone = "919876543210"
    otp, _expires_in = await mobile_auth.create_otp(
        phone,
        context={"user_id": "supplier-1", "privacy_consent_accepted": True},
    )

    assert await mobile_auth.get_otp_context(phone) == {
        "user_id": "supplier-1",
        "privacy_consent_accepted": True,
    }
    await mobile_auth.verify_otp(phone, otp)
    assert await mobile_auth.get_otp_context(phone) == {}


@pytest.mark.asyncio
async def test_refresh_token_rotates():
    claims = {"sub": "user-1", "phone": "919876543210", "role": "supplier"}
    first = await mobile_auth.issue_session(claims)
    second, stored_claims = await mobile_auth.rotate_session(first["refresh_token"])

    assert stored_claims == claims
    assert second["refresh_token"] != first["refresh_token"]
    with pytest.raises(mobile_auth.MobileAuthError, match="Session expired"):
        await mobile_auth.rotate_session(first["refresh_token"])
