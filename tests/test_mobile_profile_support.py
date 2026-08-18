import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api.routes.mobile import (
    CreateInquiryPayload,
    MobileActor,
    SupportRequestPayload,
    UpdateMobileProfilePayload,
    _remove_resolved_location_fields,
    _profile_dict,
    create_mobile_support_request,
    create_mobile_inquiry,
    test_mobile_push_notification as send_mobile_push_test,
    update_mobile_profile,
)
from app.models.message_log import MessageDirection, MessageProviderStatus
from app.models.support_request import SupportRequest
from app.models.support_message import SupportMessage, SupportMessageSender
from app.models.user import Supplier, User, UserRole


def test_mobile_profile_hides_credit_balance_when_admin_disables_credits() -> None:
    user = User(id="user-1", phone="+919999999999", name="Supplier", role=UserRole.supplier)
    supplier = Supplier(
        id="supplier-1",
        user_id=user.id,
        shop_name="Supply Co",
        categories=["Fasteners"],
        products=[],
        metadata_json={"verification_status": "approved"},
        credit_balance=25,
    )

    profile = _profile_dict(user, None, supplier, credit_system_enabled=False)

    assert profile["credit_system_enabled"] is False
    assert profile["wallet_balance"] is None


def test_supplier_cannot_mutate_admin_managed_mobile_profile() -> None:
    session = AsyncMock()
    user = User(id="user-1", phone="+919999999999", name="Supplier", role=UserRole.supplier)
    supplier = Supplier(
        id="supplier-1",
        user_id=user.id,
        shop_name="Supply Co",
        categories=["Fasteners"],
        products=[],
        metadata_json={"verification_status": "approved"},
    )
    actor = MobileActor(user_id=user.id, role="supplier", phone=user.phone)

    with (
        patch("app.api.routes.mobile._get_or_create_mobile_user", AsyncMock(return_value=user)),
        patch("app.api.routes.mobile._ensure_supplier", AsyncMock(return_value=supplier)),
    ):
        with pytest.raises(HTTPException) as error:
            asyncio.run(
                update_mobile_profile(
                    UpdateMobileProfilePayload(catalog=["Bearings"]),
                    actor,
                    session,
                )
            )

    assert error.value.status_code == 403
    assert "managed by the Yaar admin team" in error.value.detail


def test_mobile_support_request_is_added_to_admin_message_queue() -> None:
    session = AsyncMock()
    session.add = MagicMock()
    user = User(id="user-1", phone="+919999999999", name="Buyer", role=UserRole.buyer)
    actor = MobileActor(user_id=user.id, role="buyer", phone=user.phone)

    with patch("app.api.routes.mobile._get_or_create_mobile_user", AsyncMock(return_value=user)):
        response = asyncio.run(
            create_mobile_support_request(
                SupportRequestPayload(message="I need help from the Yaar team."),
                actor,
                session,
            )
        )

    added = [call.args[0] for call in session.add.call_args_list]
    support_request = next(item for item in added if isinstance(item, SupportRequest))
    support_message = next(item for item in added if isinstance(item, SupportMessage))
    assert support_request.message == "I need help from the Yaar team."
    assert support_request.channel == "app"
    assert support_request.category == "general"
    assert support_request.status.value == "open"
    assert support_message.sender == SupportMessageSender.user
    assert support_message.message == support_request.message
    assert response["contact_email"] == "krishn@yaar.buzz"
    assert "contact you shortly" in response["message"]


def test_mobile_rejects_consumer_goods_before_ai_spec_extraction() -> None:
    session = AsyncMock()
    actor = MobileActor(user_id="user-1", role="buyer", phone="+919999999999")

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            create_mobile_inquiry(
                CreateInquiryPayload(message="I need towl"),
                actor,
                session,
            )
        )

    assert error.value.status_code == 422
    assert "fasteners and industrial hardware" in error.value.detail
    session.add.assert_not_called()


def test_mobile_gps_prevents_duplicate_location_question() -> None:
    fields = ["size", "delivery_location", "quantity"]

    assert _remove_resolved_location_fields(
        fields,
        {"latitude": 23.0225, "longitude": 72.5714},
    ) == ["size", "quantity"]
    assert _remove_resolved_location_fields(fields, None) == fields


def test_mobile_push_test_uses_registered_actor_phone() -> None:
    session = AsyncMock()
    user = User(id="user-1", phone="919999999999", name="Buyer", role=UserRole.buyer)
    actor = MobileActor(user_id=user.id, role="buyer", phone=user.phone)
    ticket = {"status": "ok", "id": "expo-ticket-1"}

    with (
        patch("app.api.routes.mobile._get_or_create_mobile_user", AsyncMock(return_value=user)),
        patch("app.api.routes.mobile.MobilePushService.send_to_phone", AsyncMock(return_value=ticket)) as send,
    ):
        response = asyncio.run(send_mobile_push_test(actor, session))

    assert response == {"status": "sent", "ticket_id": "expo-ticket-1"}
    assert send.await_args.args[1].to_phone == "919999999999"
    assert send.await_args.args[1].bypass_quiet_hours is True
    session.commit.assert_awaited_once()
