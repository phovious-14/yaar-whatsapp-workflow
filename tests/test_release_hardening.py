import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api.routes.admin import (
    QuoteClarificationPayload,
    UpdateQuotePayload,
    ask_quote_clarification,
    update_quote,
)
from app.api.routes.mobile import _inquiry_dict, _matches_image_signature, _shared_contact_dict
from app.api.routes.mobile_auth import VerifyOtpPayload, verify_whatsapp_otp
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.quote import Quote
from app.models.user import User
from app.services.inquiry_scope import classify_inquiry_scope, validate_spec_value


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I need hssdhikk", "out_of_scope"),
        ("Need M8 x 25 stainless steel bolts", "in_scope"),
        ("I need a towel", "out_of_scope"),
        ("Need something for a machine", "needs_review"),
    ],
)
def test_inquiry_scope_requires_a_recognizable_industrial_item(text: str, expected: str) -> None:
    assert classify_inquiry_scope(text).status == expected


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("quantity", "hdhddh"),
        ("quantity", "0 pcs"),
        ("material", "bfdfbbdbdhj"),
        ("product", "lunchbox"),
    ],
)
def test_specification_values_reject_nonsense(field: str, value: str) -> None:
    with pytest.raises(ValueError):
        validate_spec_value(field, value)


def test_new_mobile_account_requires_consent_before_consuming_otp() -> None:
    session = AsyncMock()
    result = MagicMock()
    result.scalar_one_or_none.return_value = None
    session.execute = AsyncMock(return_value=result)
    payload = VerifyOtpPayload(
        phone="9876543210",
        code="123456",
        privacy_consent_accepted=False,
    )

    with patch("app.api.routes.mobile_auth.verify_otp", AsyncMock()) as verify:
        with pytest.raises(HTTPException) as error:
            asyncio.run(verify_whatsapp_otp(payload, session))

    assert error.value.status_code == 422
    verify.assert_not_awaited()


def test_supplier_inquiry_payload_removes_buyer_private_data() -> None:
    inquiry = Inquiry(
        id="inquiry-1",
        buyer_id="buyer-1",
        raw_message="Call me at 9999999999 and deliver to my exact address",
        status=InquiryStatus.waiting_for_quotes,
        location="22.95, 72.65",
        structured_json={
            "product": "M8 bolt",
            "quantity": "500 pcs",
            "phone": "9999999999",
            "address": "Private address",
        },
        metadata_json={
            "short_code": "YQ-TEST",
            "product_name": "M8 bolt",
            "gps": {"lat": 22.95, "lng": 72.65},
            "mobile_user_id": "private-user-id",
        },
    )

    payload = _inquiry_dict(inquiry, audience="supplier")

    assert "buyer_id" not in payload
    assert payload["raw_message"] == "M8 bolt"
    assert payload["location"] == "Delivery area available after buyer confirmation"
    assert "22.95" not in payload["location"]
    assert "phone" not in payload["structured_json"]
    assert "address" not in payload["structured_json"]
    assert "gps" not in payload["metadata_json"]


def test_shared_contact_uses_normalized_account_phone() -> None:
    user = User(phone="919876543210", name="Aarav")

    payload = _shared_contact_dict("supplier", user, "Aarav Fasteners")

    assert payload == {
        "role": "supplier",
        "name": "Aarav",
        "business_name": "Aarav Fasteners",
        "phone": "919876543210",
    }


def test_shared_contact_is_not_returned_without_an_account_phone() -> None:
    assert _shared_contact_dict("buyer", None) is None


def test_product_photo_signatures_are_validated() -> None:
    assert _matches_image_signature("image/jpeg", b"\xff\xd8\xffanything")
    assert _matches_image_signature("image/png", b"\x89PNG\r\n\x1a\nanything")
    assert _matches_image_signature("image/webp", b"RIFF1234WEBPanything")
    assert not _matches_image_signature("image/jpeg", b"not-an-image")
    assert not _matches_image_signature("image/svg+xml", b"<svg></svg>")


@pytest.mark.parametrize("operation", ["update", "clarification"])
def test_admin_quote_mutations_cannot_reopen_terminal_inquiry(operation: str) -> None:
    quote = Quote(id="quote-1", inquiry_id="inquiry-1", supplier_id="supplier-1", structured_json={})
    inquiry = Inquiry(
        id="inquiry-1",
        buyer_id="buyer-1",
        raw_message="M8 bolts",
        status=InquiryStatus.supplier_selected,
        structured_json={},
        metadata_json={},
    )
    session = AsyncMock()
    session.get.side_effect = [quote, inquiry]

    with pytest.raises(HTTPException) as error:
        if operation == "update":
            asyncio.run(update_quote("quote-1", UpdateQuotePayload(price=12), session, True))
        else:
            asyncio.run(
                ask_quote_clarification(
                    "quote-1",
                    QuoteClarificationPayload(message="Please confirm delivery"),
                    session,
                    True,
                )
            )

    assert error.value.status_code == 409
    session.commit.assert_not_awaited()
