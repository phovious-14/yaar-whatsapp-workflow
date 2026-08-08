from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inquiry import Inquiry, InquiryStatus
from app.models.user import Buyer


REORDERABLE_INQUIRY_STATUSES = {
    InquiryStatus.supplier_selected,
    InquiryStatus.closed,
    InquiryStatus.expired,
}


def _reorder_metadata(source: Inquiry, source_channel: str, idempotency_key: str) -> dict:
    source_metadata = source.metadata_json or {}
    return {
        "short_code": f"YQ-{uuid4().hex[:6].upper()}",
        "product_category": source_metadata.get("product_category"),
        "product_key": source_metadata.get("product_key"),
        "product_name": source_metadata.get("product_name"),
        "source_channel": source_channel,
        "reordered_from_inquiry_id": source.id,
        "reorder_key": idempotency_key,
        "review_required": True,
        "prefilled_review": True,
    }


async def create_reorder_draft(
    session: AsyncSession,
    buyer: Buyer,
    source: Inquiry,
    *,
    source_channel: str,
    idempotency_key: str,
) -> tuple[Inquiry, bool]:
    if source.buyer_id != buyer.id:
        raise HTTPException(status_code=403, detail="Not authorized for this inquiry")
    if source.status not in REORDERABLE_INQUIRY_STATUSES:
        raise HTTPException(status_code=409, detail="Only completed or expired requests can be reordered")

    recent = (
        await session.execute(
            select(Inquiry)
            .where(Inquiry.buyer_id == buyer.id)
            .order_by(Inquiry.created_at.desc())
            .limit(30)
        )
    ).scalars().all()
    existing = next(
        (
            inquiry
            for inquiry in recent
            if (inquiry.metadata_json or {}).get("reorder_key") == idempotency_key
        ),
        None,
    )
    if existing:
        return existing, True

    structured = dict(source.structured_json or {})
    location = source.location or structured.get("location")
    urgency = source.urgency or structured.get("urgency")
    draft = Inquiry(
        buyer_id=buyer.id,
        raw_message=source.raw_message,
        structured_json=structured,
        status=InquiryStatus.ready_to_route,
        missing_fields=[],
        location=location,
        urgency=urgency,
        expires_at=None,
        metadata_json=_reorder_metadata(source, source_channel, idempotency_key),
    )
    session.add(draft)
    await session.flush()
    return draft, False
