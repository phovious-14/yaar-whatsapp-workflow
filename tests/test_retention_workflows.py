import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

from app.models.inquiry import Inquiry, InquiryStatus
from app.models.user import Buyer
from app.services.inquiry_reorder import create_reorder_draft
from app.services.mobile_retention import build_buyer_weekly_digest


def _scalar_result(value):
    result = MagicMock()
    result.scalar_one.return_value = value
    return result


def test_reorder_copies_specs_without_winner_or_routing_state() -> None:
    session = AsyncMock()
    session.add = MagicMock()
    recent = MagicMock()
    recent.scalars.return_value.all.return_value = []
    session.execute.return_value = recent
    buyer = Buyer(id="buyer-1", user_id="user-1")
    source = Inquiry(
        id="inquiry-1",
        buyer_id=buyer.id,
        raw_message="Need M8 bolts, 500 pcs",
        structured_json={"product": "M8 bolts", "quantity": 500, "location": "Odhav"},
        status=InquiryStatus.supplier_selected,
        location="Odhav",
        urgency="normal",
        metadata_json={
            "product_name": "M8 bolts",
            "confirmed_supplier_id": "supplier-1",
            "confirmed_quote_id": "quote-1",
        },
    )

    draft, idempotent = asyncio.run(
        create_reorder_draft(
            session,
            buyer,
            source,
            source_channel="app",
            idempotency_key="app-reorder-123",
            location="Odhav Industrial Estate",
            gps={"latitude": 23.021, "longitude": 72.651},
        )
    )

    assert not idempotent
    assert draft.status == InquiryStatus.ready_to_route
    assert draft.structured_json["quantity"] == 500
    assert draft.structured_json["location"] == "Odhav Industrial Estate"
    assert draft.metadata_json["gps"]["latitude"] == 23.021
    assert draft.metadata_json["reordered_from_inquiry_id"] == source.id
    assert draft.metadata_json["review_required"] is True
    assert draft.metadata_json["prefilled_review"] is True
    assert "confirmed_supplier_id" not in draft.metadata_json
    session.add.assert_called_once_with(draft)


def test_reorder_without_fresh_gps_waits_for_location() -> None:
    session = AsyncMock()
    session.add = MagicMock()
    recent = MagicMock()
    recent.scalars.return_value.all.return_value = []
    session.execute.return_value = recent
    buyer = Buyer(id="buyer-1", user_id="user-1")
    source = Inquiry(
        id="inquiry-1",
        buyer_id=buyer.id,
        raw_message="Need M8 bolts",
        structured_json={"product": "M8 bolts", "location": "Old address"},
        status=InquiryStatus.closed,
        location="Old address",
    )

    draft, _ = asyncio.run(
        create_reorder_draft(
            session,
            buyer,
            source,
            source_channel="whatsapp",
            idempotency_key="whatsapp-reorder-123",
        )
    )

    assert draft.status == InquiryStatus.missing_specs
    assert draft.missing_fields == ["location"]
    assert draft.location is None
    assert "location" not in draft.structured_json


def test_weekly_digest_is_absent_without_real_activity() -> None:
    session = AsyncMock()
    session.execute.side_effect = [_scalar_result(0) for _ in range(4)]

    digest = asyncio.run(
        build_buyer_weekly_digest(
            session,
            Buyer(id="buyer-1", user_id="user-1"),
            now=datetime(2026, 8, 8, 12, tzinfo=UTC),
        )
    )

    assert digest is None


def test_weekly_digest_uses_only_measured_activity_counts() -> None:
    session = AsyncMock()
    session.execute.side_effect = [
        _scalar_result(2),
        _scalar_result(1),
        _scalar_result(0),
        _scalar_result(1),
    ]

    digest = asyncio.run(
        build_buyer_weekly_digest(
            session,
            Buyer(id="buyer-1", user_id="user-1"),
            now=datetime(2026, 8, 8, 12, tzinfo=UTC),
        )
    )

    assert digest is not None
    assert digest.metrics == {"new_quotes": 2, "needs_action": 1, "confirmed": 0, "expiring": 1}
    assert "2 naye quotes" in digest.body
