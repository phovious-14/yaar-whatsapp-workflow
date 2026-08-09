import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from app.api.routes.mobile import (
    MobileActor,
    SupportRequestPayload,
    UpdateMobileProfilePayload,
    _profile_dict,
    create_mobile_support_request,
    update_mobile_profile,
)
from app.models.message_log import MessageDirection, MessageProviderStatus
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
                SupportRequestPayload(channel="whatsapp", message="I need help from the Yaar team."),
                actor,
                session,
            )
        )

    support_request = session.add.call_args.args[0]
    assert support_request.message_type == "support_request"
    assert support_request.direction == MessageDirection.inbound
    assert support_request.provider_status == MessageProviderStatus.received
    assert support_request.raw_payload == {"source": "mobile_app", "channel": "whatsapp"}
    assert response["contact_email"] == "krishn@yaar.buzz"
    assert "contact you shortly" in response["message"]
