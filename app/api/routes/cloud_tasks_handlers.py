"""Cloud Tasks HTTP callback endpoints.

Cloud Tasks delivers delayed jobs (supplier followup reminders and inquiry
expiry) as HTTP POST requests to these endpoints. The URLs here must match
the ones configured in ``app.cloud.cloud_tasks_service``.
"""

import structlog
from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.gcp_auth import verify_gcp_oidc_token
from app.core.database import get_session
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.user import Supplier, User
from app.services.whatsapp_client import WhatsAppClient

router = APIRouter()
logger = structlog.get_logger(__name__)


@router.post("/supplier-followup", dependencies=[Depends(verify_gcp_oidc_token)])
async def handle_supplier_followup(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """Send a followup reminder to a supplier who hasn't responded yet.

    Called by Cloud Tasks after ``delay_minutes`` configured in
    ``CloudTasksService.schedule_supplier_followup``.
    """
    payload = await request.json()
    inquiry_id = payload.get("inquiry_id")
    supplier_id = payload.get("supplier_id")

    if not inquiry_id or not supplier_id:
        logger.warning("supplier_followup_missing_params", payload=payload)
        return {"status": "invalid_payload"}

    logger.info("supplier_followup_triggered", inquiry_id=inquiry_id, supplier_id=supplier_id)

    try:
        # Look up the inquiry and verify it's still awaiting quotes.
        inquiry = (
            await session.execute(select(Inquiry).where(Inquiry.id == inquiry_id))
        ).scalar_one_or_none()

        if not inquiry:
            logger.warning("supplier_followup_inquiry_not_found", inquiry_id=inquiry_id)
            return {"status": "inquiry_not_found"}

        active_statuses = (
            InquiryStatus.routed_to_suppliers,
            InquiryStatus.waiting_for_quotes,
            InquiryStatus.quote_incomplete,
        )
        if inquiry.status not in active_statuses:
            logger.info(
                "supplier_followup_skipped",
                inquiry_id=inquiry_id,
                status=inquiry.status,
            )
            return {"status": "skipped_wrong_status"}

        # Check the supplier route status — only follow up if still 'sent'.
        route = (
            await session.execute(
                select(InquirySupplierRoute).where(
                    InquirySupplierRoute.inquiry_id == inquiry_id,
                    InquirySupplierRoute.supplier_id == supplier_id,
                    InquirySupplierRoute.status == InquirySupplierRouteStatus.sent,
                )
            )
        ).scalar_one_or_none()

        if not route:
            logger.info("supplier_followup_skipped_already_replied", supplier_id=supplier_id)
            return {"status": "skipped_already_replied"}

        # Find the supplier's phone number.
        supplier = (
            await session.execute(select(Supplier).where(Supplier.id == supplier_id))
        ).scalar_one_or_none()

        if not supplier:
            logger.warning("supplier_followup_supplier_not_found", supplier_id=supplier_id)
            return {"status": "supplier_not_found"}

        supplier_user = (
            await session.execute(select(User).where(User.id == supplier.user_id))
        ).scalar_one_or_none()

        if not supplier_user:
            return {"status": "supplier_user_not_found"}

        # Build the product description from structured_json.
        product_desc = inquiry.structured_json.get("product", "a product") if inquiry.structured_json else "a product"

        # Send followup reminder if retry_count < 2, else mark as unresponded.
        if route.retry_count < 2:
            client = WhatsAppClient()
            try:
                await client.send_text(
                    supplier_user.phone,
                    f"🔔 Reminder: You have a pending inquiry for *{product_desc}*.\n\n"
                    "Please reply with your quote (price, delivery time) or type *decline* to skip.",
                )
            except Exception:
                logger.exception("supplier_followup_send_failed", supplier_id=supplier_id)

            route.retry_count += 1
            await session.commit()

            try:
                from app.cloud.cloud_tasks_service import CloudTasksService
                CloudTasksService().schedule_supplier_followup(
                    inquiry_id=inquiry_id,
                    supplier_id=supplier_id,
                    delay_minutes=30,
                )
            except Exception:
                pass
        else:
            route.status = InquirySupplierRouteStatus.no_response
            route.metadata_json = {
                **(route.metadata_json or {}),
                "unresponded": True,
            }
            await session.commit()
            logger.info("supplier_followup_marked_unresponded", supplier_id=supplier_id, inquiry_id=inquiry_id)

        return {"status": "ok"}
    except Exception:
        logger.exception("supplier_followup_failed", inquiry_id=inquiry_id, supplier_id=supplier_id)
        return {"status": "error"}


@router.post("/inquiry-expiry", dependencies=[Depends(verify_gcp_oidc_token)])
async def handle_inquiry_expiry(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    """Expire an inquiry that hasn't received enough quotes in time.

    Called by Cloud Tasks after ``delay_minutes`` configured in
    ``CloudTasksService.schedule_inquiry_expiry``.
    """
    payload = await request.json()
    inquiry_id = payload.get("inquiry_id")

    if not inquiry_id:
        logger.warning("inquiry_expiry_missing_id", payload=payload)
        return {"status": "invalid_payload"}

    logger.info("inquiry_expiry_triggered", inquiry_id=inquiry_id)

    try:
        inquiry = (
            await session.execute(select(Inquiry).where(Inquiry.id == inquiry_id))
        ).scalar_one_or_none()

        if not inquiry:
            logger.warning("inquiry_expiry_not_found", inquiry_id=inquiry_id)
            return {"status": "inquiry_not_found"}

        # Only expire inquiries that are still waiting for quotes.
        active_statuses = (
            InquiryStatus.routed_to_suppliers,
            InquiryStatus.waiting_for_quotes,
            InquiryStatus.quote_incomplete,
        )
        if inquiry.status not in active_statuses:
            logger.info(
                "inquiry_expiry_skipped",
                inquiry_id=inquiry_id,
                status=inquiry.status,
            )
            return {"status": "skipped_wrong_status"}

        # Mark as expired.
        inquiry.status = InquiryStatus.expired

        # Mark remaining 'sent' supplier routes as no_response.
        open_routes = (
            await session.execute(
                select(InquirySupplierRoute).where(
                    InquirySupplierRoute.inquiry_id == inquiry_id,
                    InquirySupplierRoute.status == InquirySupplierRouteStatus.sent,
                )
            )
        ).scalars().all()
        for route in open_routes:
            route.status = InquirySupplierRouteStatus.no_response

        await session.commit()

        # Best-effort buyer notification via the buyer's user record.
        try:
            from app.models.user import Buyer

            buyer = (
                await session.execute(select(Buyer).where(Buyer.id == inquiry.buyer_id))
            ).scalar_one_or_none()
            if buyer:
                buyer_user = (
                    await session.execute(select(User).where(User.id == buyer.user_id))
                ).scalar_one_or_none()
                if buyer_user:
                    product_desc = inquiry.structured_json.get("product", "your product") if inquiry.structured_json else "your product"
                    client = WhatsAppClient()
                    await client.send_text(
                        buyer_user.phone,
                        f"⏰ Your inquiry for *{product_desc}* has expired without enough supplier quotes. "
                        "You can submit a new inquiry anytime by sending your requirement.",
                    )
        except Exception:
            logger.exception("inquiry_expiry_notification_failed", inquiry_id=inquiry_id)

        return {"status": "ok"}
    except Exception:
        logger.exception("inquiry_expiry_failed", inquiry_id=inquiry_id)
        return {"status": "error"}
