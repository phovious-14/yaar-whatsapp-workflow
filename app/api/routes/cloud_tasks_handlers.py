"""Authenticated Cloud Tasks callbacks for delayed workflow operations."""

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.cloud_tasks_service import CloudTasksService
from app.core.database import get_session
from app.core.gcp_auth import verify_gcp_oidc_token
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.quote import Quote
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.user import Buyer, Supplier, User
from app.services.outbox import deliver_pending_outbox, queue_outbox_message

router = APIRouter()
logger = structlog.get_logger(__name__)

ACTIVE_INQUIRY_STATUSES = (
    InquiryStatus.routed_to_suppliers,
    InquiryStatus.waiting_for_quotes,
    InquiryStatus.quote_incomplete,
    InquiryStatus.quotes_ready,
)


@router.post("/supplier-followup", dependencies=[Depends(verify_gcp_oidc_token)])
async def handle_supplier_followup(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    payload = await request.json()
    inquiry_id = payload.get("inquiry_id")
    supplier_id = payload.get("supplier_id")
    retry_number = payload.get("retry_number", 0)
    generation = str(payload.get("generation") or "initial")
    if not inquiry_id or not supplier_id or not isinstance(retry_number, int):
        raise HTTPException(status_code=400, detail="Invalid supplier followup payload")

    source_id = (
        f"task:supplier-followup:{inquiry_id}:{supplier_id}:"
        f"{generation}:{retry_number}"
    )
    try:
        if await deliver_pending_outbox(session, source_id):
            return {"status": "delivered_pending"}

        inquiry = (
            await session.execute(select(Inquiry).where(Inquiry.id == inquiry_id))
        ).scalar_one_or_none()
        if not inquiry:
            return {"status": "inquiry_not_found"}
        if inquiry.status not in ACTIVE_INQUIRY_STATUSES:
            return {"status": "skipped_wrong_status"}

        route = (
            await session.execute(
                select(InquirySupplierRoute)
                .where(
                    InquirySupplierRoute.inquiry_id == inquiry_id,
                    InquirySupplierRoute.supplier_id == supplier_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if not route or route.status != InquirySupplierRouteStatus.sent:
            return {"status": "skipped_already_replied"}
        if (route.metadata_json or {}).get("followup_generation", "initial") != generation:
            return {"status": "skipped_stale_generation"}
        if route.retry_count > retry_number:
            return {"status": "already_processed"}
        if route.retry_count < retry_number:
            raise RuntimeError("Followup task arrived before the previous retry committed")

        if route.retry_count >= 2:
            route.status = InquirySupplierRouteStatus.no_response
            route.metadata_json = {**(route.metadata_json or {}), "unresponded": True}
            await session.commit()
            return {"status": "marked_unresponded"}

        supplier = (
            await session.execute(select(Supplier).where(Supplier.id == supplier_id))
        ).scalar_one_or_none()
        supplier_user = (
            await session.execute(select(User).where(User.id == supplier.user_id))
        ).scalar_one_or_none() if supplier else None
        if not supplier_user:
            raise RuntimeError("Supplier user record is missing")

        product = (
            (inquiry.metadata_json or {}).get("product_name")
            or (inquiry.metadata_json or {}).get("product_key")
            or (inquiry.structured_json or {}).get("product")
            or (inquiry.structured_json or {}).get("item")
            or "a hardware item"
        )
        queue_outbox_message(
            session,
            source_message_id=source_id,
            index=0,
            to_phone=supplier_user.phone,
            kind="text",
            body=(
                f"Reminder: You have a pending inquiry for *{product}*.\n\n"
                "Please reply with your quote (price, delivery time) or type "
                "*decline* to skip."
            ),
        )
        route.retry_count += 1
        CloudTasksService().schedule_supplier_followup(
            inquiry_id=inquiry_id,
            supplier_id=supplier_id,
            delay_minutes=30,
            retry_number=route.retry_count,
            generation=generation,
        )
        await session.commit()
        await deliver_pending_outbox(session, source_id)
        return {"status": "ok"}
    except HTTPException:
        raise
    except Exception as exc:
        await session.rollback()
        logger.exception(
            "supplier_followup_failed",
            inquiry_id=inquiry_id,
            supplier_id=supplier_id,
        )
        raise HTTPException(status_code=500, detail="Supplier followup failed") from exc


@router.post("/inquiry-expiry", dependencies=[Depends(verify_gcp_oidc_token)])
async def handle_inquiry_expiry(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    payload = await request.json()
    inquiry_id = payload.get("inquiry_id")
    if not inquiry_id:
        raise HTTPException(status_code=400, detail="Invalid inquiry expiry payload")

    source_id = f"task:inquiry-expiry:{inquiry_id}"
    try:
        if await deliver_pending_outbox(session, source_id):
            return {"status": "delivered_pending"}

        inquiry = (
            await session.execute(
                select(Inquiry).where(Inquiry.id == inquiry_id).with_for_update()
            )
        ).scalar_one_or_none()
        if not inquiry:
            return {"status": "inquiry_not_found"}
        if inquiry.status not in ACTIVE_INQUIRY_STATUSES:
            return {"status": "skipped_wrong_status"}

        open_route_rows = (
            await session.execute(
                select(InquirySupplierRoute, Supplier, User)
                .join(Supplier, Supplier.id == InquirySupplierRoute.supplier_id)
                .join(User, User.id == Supplier.user_id)
                .where(
                    InquirySupplierRoute.inquiry_id == inquiry_id,
                    InquirySupplierRoute.status == InquirySupplierRouteStatus.sent,
                )
            )
        ).all()
        for route, _supplier, _supplier_user in open_route_rows:
            route.status = InquirySupplierRouteStatus.no_response

        buyer = (
            await session.execute(select(Buyer).where(Buyer.id == inquiry.buyer_id))
        ).scalar_one_or_none()
        buyer_user = (
            await session.execute(select(User).where(User.id == buyer.user_id))
        ).scalar_one_or_none() if buyer else None
        quote_count = (
            await session.execute(
                select(func.count(Quote.id)).where(
                    Quote.inquiry_id == inquiry.id,
                    Quote.is_current.is_(True),
                )
            )
        ).scalar_one()
        if buyer_user:
            product = (
                (inquiry.metadata_json or {}).get("product_name")
                or (inquiry.metadata_json or {}).get("product_key")
                or (inquiry.structured_json or {}).get("product")
                or (inquiry.structured_json or {}).get("item")
                or "your hardware request"
            )
            buyer_body = (
                f"Quote collection closed for {product} ({(inquiry.metadata_json or {}).get('short_code', inquiry.id)}). "
                f"You received {quote_count} quote{'s' if quote_count != 1 else ''}. "
                "Type inquiries to compare them."
                if quote_count
                else (
                    f"Your inquiry for {product} expired without a usable supplier quote. "
                    "You can submit a new inquiry anytime."
                )
            )
            queue_outbox_message(
                session,
                source_message_id=source_id,
                index=0,
                to_phone=buyer_user.phone,
                kind="text",
                body=buyer_body,
            )

        for index, (_route, _supplier, supplier_user) in enumerate(open_route_rows, start=1):
            queue_outbox_message(
                session,
                source_message_id=source_id,
                index=index,
                to_phone=supplier_user.phone,
                kind="text",
                body=(
                    f"The quote window for {(inquiry.metadata_json or {}).get('short_code', inquiry.id)} "
                    "has closed. No further quote is required."
                ),
            )

        inquiry.status = InquiryStatus.buyer_reviewing if quote_count else InquiryStatus.expired
        await session.commit()
        await deliver_pending_outbox(session, source_id)
        return {"status": "ok"}
    except HTTPException:
        raise
    except Exception as exc:
        await session.rollback()
        logger.exception("inquiry_expiry_failed", inquiry_id=inquiry_id)
        raise HTTPException(status_code=500, detail="Inquiry expiry failed") from exc
