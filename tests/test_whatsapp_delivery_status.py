from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.routes.webhooks import _update_message_status
from app.models.message_log import MessageLog, MessageProviderStatus
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus


def _scalar_result(value):
    result = MagicMock()
    result.scalar_one_or_none.return_value = value
    return result


@pytest.mark.asyncio
async def test_failed_meta_callback_marks_supplier_route_failed() -> None:
    message_log = MessageLog(
        provider_message_id="wamid.supplier",
        provider_status=MessageProviderStatus.sent,
        payload_json={},
    )
    route = InquirySupplierRoute(
        id="route-1",
        inquiry_id="inquiry-1",
        supplier_id="supplier-1",
        status=InquirySupplierRouteStatus.sent,
        metadata_json={"provider_message_id": "wamid.supplier"},
    )
    session = AsyncMock()
    session.execute.side_effect = [_scalar_result(message_log), _scalar_result(route)]

    await _update_message_status(
        session,
        {
            "provider_message_id": "wamid.supplier",
            "status": "failed",
            "raw": {"errors": [{"title": "Recipient unavailable"}]},
        },
    )

    assert message_log.provider_status == MessageProviderStatus.failed
    assert route.status == InquirySupplierRouteStatus.failed
    assert route.last_error == "Recipient unavailable"
    assert route.metadata_json["delivery_status"] == "failed"


@pytest.mark.asyncio
async def test_delivered_meta_callback_updates_route_delivery_detail() -> None:
    message_log = MessageLog(
        provider_message_id="wamid.supplier",
        provider_status=MessageProviderStatus.sent,
        payload_json={},
    )
    route = InquirySupplierRoute(
        id="route-1",
        inquiry_id="inquiry-1",
        supplier_id="supplier-1",
        status=InquirySupplierRouteStatus.sent,
        metadata_json={"provider_message_id": "wamid.supplier"},
    )
    session = AsyncMock()
    session.execute.side_effect = [_scalar_result(message_log), _scalar_result(route)]

    await _update_message_status(
        session,
        {
            "provider_message_id": "wamid.supplier",
            "status": "delivered",
            "raw": {"status": "delivered"},
        },
    )

    assert message_log.provider_status == MessageProviderStatus.delivered
    assert route.status == InquirySupplierRouteStatus.sent
    assert route.metadata_json["delivery_status"] == "delivered"


@pytest.mark.asyncio
async def test_delivered_meta_callback_recovers_stale_failed_route() -> None:
    message_log = MessageLog(
        provider_message_id="wamid.supplier",
        provider_status=MessageProviderStatus.sent,
        payload_json={},
    )
    route = InquirySupplierRoute(
        id="route-1",
        inquiry_id="inquiry-1",
        supplier_id="supplier-1",
        status=InquirySupplierRouteStatus.failed,
        metadata_json={"provider_message_id": "wamid.supplier"},
        last_error="Temporary provider failure",
    )
    session = AsyncMock()
    session.execute.side_effect = [_scalar_result(message_log), _scalar_result(route)]

    await _update_message_status(
        session,
        {
            "provider_message_id": "wamid.supplier",
            "status": "delivered",
            "raw": {"status": "delivered"},
        },
    )

    assert route.status == InquirySupplierRouteStatus.sent
    assert route.sent_at is not None
    assert route.last_error is None
