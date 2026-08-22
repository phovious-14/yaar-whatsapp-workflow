from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.outbox import OutboundMessageOutbox, OutboxStatus
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.services.outbox import (
    InactiveSupplierError,
    _send_outbox_message,
    deliver_pending_outbox,
    queue_workflow_responses,
)
from app.services.whatsapp_client import WhatsAppClient
from app.services.whatsapp_window import WhatsAppWindowClosedError
from app.services.workflow_orchestrator import OutboundMessage, WorkflowResult


def test_routing_acknowledgement_is_queued_before_supplier_fanout() -> None:
    session = MagicMock()
    workflow = WorkflowResult(
        handled=True,
        response_text="Suppliers found",
        response_first=True,
        extra_outbound_messages=[
            OutboundMessage(
                to_phone="919888888888",
                body="New matched lead",
                route_id="route-1",
            )
        ],
    )

    queue_workflow_responses(
        session,
        workflow,
        from_phone="919999999999",
        source_message_id="wamid.confirm",
    )

    buyer_item = session.add.call_args_list[0].args[0]
    supplier_item = session.add.call_args_list[1].args[0]
    assert buyer_item.to_phone == "919999999999"
    assert buyer_item.body_text == "Suppliers found"
    assert supplier_item.to_phone == "919888888888"
    assert supplier_item.payload_json["route_id"] == "route-1"


@pytest.mark.asyncio
async def test_outbox_suppresses_delivery_to_inactive_supplier() -> None:
    item = OutboundMessageOutbox(
        source_message_id="lead-1",
        source_environment="local",
        dedupe_key="lead-1:0",
        to_phone="919888888888",
        message_kind="text",
        body_text="New matched lead",
        status=OutboxStatus.pending,
    )
    result = MagicMock()
    result.scalar_one_or_none.return_value = "supplier-1"
    session = AsyncMock()
    session.execute.return_value = result
    client = MagicMock(spec=WhatsAppClient)

    with pytest.raises(InactiveSupplierError, match="delivery suppressed"):
        await _send_outbox_message(session, client, item)

    client.send_text.assert_not_called()


@pytest.mark.asyncio
async def test_closed_supplier_window_does_not_block_buyer_acknowledgement() -> None:
    buyer_item = OutboundMessageOutbox(
        source_message_id="wamid.confirm",
        source_environment="local",
        dedupe_key="wamid.confirm:0",
        to_phone="919999999999",
        message_kind="text",
        body_text="Suppliers found",
        status=OutboxStatus.pending,
    )
    supplier_item = OutboundMessageOutbox(
        source_message_id="wamid.confirm",
        source_environment="local",
        dedupe_key="wamid.confirm:1",
        to_phone="919888888888",
        message_kind="interactive_buttons",
        body_text="New matched lead",
        payload_json={"route_id": "route-1", "buttons": []},
        status=OutboxStatus.pending,
    )
    route = InquirySupplierRoute(
        id="route-1",
        inquiry_id="inquiry-1",
        supplier_id="supplier-1",
        status=InquirySupplierRouteStatus.queued,
        metadata_json={},
    )
    result = MagicMock()
    result.scalars.return_value.all.return_value = [buyer_item, supplier_item]
    session = AsyncMock()
    session.add = MagicMock()
    session.execute.return_value = result
    session.get.return_value = route

    with patch(
        "app.services.outbox._send_outbox_message",
        new=AsyncMock(
            side_effect=[
                ({"messages": [{"id": "wamid.buyer"}]}, "text"),
                WhatsAppWindowClosedError("Activity template unavailable"),
            ]
        ),
    ):
        delivered = await deliver_pending_outbox(session, "wamid.confirm")

    assert delivered == 1
    assert buyer_item.status == OutboxStatus.sent
    assert supplier_item.status == OutboxStatus.failed
    assert route.status == InquirySupplierRouteStatus.failed
    assert route.sent_at is None
    assert "template unavailable" in route.last_error.lower()
    assert session.commit.await_count == 2


@pytest.mark.asyncio
async def test_transient_supplier_failure_keeps_retry_without_undoing_buyer_ack() -> None:
    buyer_item = OutboundMessageOutbox(
        source_message_id="wamid.confirm",
        source_environment="local",
        dedupe_key="wamid.confirm:0",
        to_phone="919999999999",
        message_kind="text",
        body_text="Suppliers found",
        status=OutboxStatus.pending,
    )
    supplier_item = OutboundMessageOutbox(
        source_message_id="wamid.confirm",
        source_environment="local",
        dedupe_key="wamid.confirm:1",
        to_phone="919888888888",
        message_kind="interactive_buttons",
        body_text="New matched lead",
        payload_json={"route_id": "route-1", "buttons": []},
        status=OutboxStatus.pending,
    )
    route = InquirySupplierRoute(
        id="route-1",
        inquiry_id="inquiry-1",
        supplier_id="supplier-1",
        status=InquirySupplierRouteStatus.queued,
        metadata_json={},
    )
    result = MagicMock()
    result.scalars.return_value.all.return_value = [buyer_item, supplier_item]
    session = AsyncMock()
    session.add = MagicMock()
    session.execute.return_value = result
    session.get.return_value = route

    with (
        patch(
            "app.services.outbox._send_outbox_message",
            new=AsyncMock(
                side_effect=[
                    ({"messages": [{"id": "wamid.buyer"}]}, "text"),
                    RuntimeError("Meta temporarily unavailable"),
                ]
            ),
        ),
        pytest.raises(RuntimeError, match="remain pending for retry"),
    ):
        await deliver_pending_outbox(session, "wamid.confirm")

    assert buyer_item.status == OutboxStatus.sent
    assert supplier_item.status == OutboxStatus.pending
    assert route.status == InquirySupplierRouteStatus.failed
