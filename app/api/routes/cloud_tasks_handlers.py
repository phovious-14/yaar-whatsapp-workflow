"""Authenticated Cloud Tasks callbacks for delayed workflow operations."""

from datetime import UTC, datetime, timedelta
import structlog
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.cloud_tasks_service import CloudTasksService
from app.core.config import settings
from app.core.database import get_session
from app.core.gcp_auth import verify_gcp_oidc_token
from app.core.phone import normalize_phone, phone_lookup_values
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.message_log import MessageDirection, MessageLog
from app.models.quote import Quote
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.user import Buyer, Supplier, User
from app.services.outbox import deliver_pending_outbox, queue_outbox_message
from app.services.mobile_push import MobilePushMessage, MobilePushService, dispatch_mobile_pushes
from app.services.mobile_retention import send_weekly_buyer_digests

router = APIRouter()
logger = structlog.get_logger(__name__)

ACTIVE_INQUIRY_STATUSES = (
    InquiryStatus.routed_to_suppliers,
    InquiryStatus.waiting_for_quotes,
    InquiryStatus.quote_incomplete,
    InquiryStatus.quotes_ready,
)


@router.post("/whatsapp-window-reminder", dependencies=[Depends(verify_gcp_oidc_token)])
async def handle_whatsapp_window_reminder(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    if settings.app_primary_channel:
        return {"status": "skipped_app_primary"}
    payload = await request.json()
    raw_phone = payload.get("phone")
    provider_message_id = payload.get("provider_message_id")
    if not raw_phone or not provider_message_id:
        raise HTTPException(status_code=400, detail="Invalid WhatsApp window reminder payload")
    phone = normalize_phone(raw_phone, settings.default_country_code)
    lookup_values = phone_lookup_values(phone, settings.default_country_code)

    latest = (
        await session.execute(
            select(MessageLog)
            .where(
                MessageLog.phone.in_(lookup_values),
                MessageLog.direction == MessageDirection.inbound,
            )
            .order_by(MessageLog.created_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if not latest:
        return {"status": "skipped_no_activity"}
    if latest.provider_message_id != provider_message_id:
        if latest.provider_message_id:
            CloudTasksService().schedule_whatsapp_window_reminder(
                phone,
                latest.provider_message_id,
            )
            return {"status": "rescheduled_latest"}
        return {"status": "skipped_stale"}

    received_at = latest.created_at
    if received_at.tzinfo is None:
        received_at = received_at.replace(tzinfo=UTC)
    age = datetime.now(UTC) - received_at
    if age < timedelta(hours=22, minutes=45):
        return {"status": "skipped_outside_reminder_window"}

    supplier_row = (
        await session.execute(
            select(User, Supplier)
            .join(Supplier, Supplier.user_id == User.id)
            .where(User.phone.in_(lookup_values))
        )
    ).first()
    if not supplier_row:
        return {"status": "skipped_not_supplier"}
    user, supplier = supplier_row
    if (
        not user.is_active
        or not supplier.is_active
        or (supplier.metadata_json or {}).get("verification_status") != "approved"
        or (supplier.metadata_json or {}).get("accepting_leads") is False
    ):
        return {"status": "skipped_inactive_supplier"}

    source_id = f"task:whatsapp-window:{provider_message_id}"
    if await deliver_pending_outbox(session, source_id):
        return {"status": "delivered_pending"}
    reminder_body = (
        "⏳ *WhatsApp replies are paused*\n\n"
        "Reply *HI* to reopen WhatsApp replies. Mobile app notifications continue normally."
        if age >= timedelta(hours=24)
        else (
            "⏳ *WhatsApp replies pause in 1 hour*\n\n"
            "Reply *HI* to keep receiving supplier inquiries here. Mobile app notifications continue normally."
        )
    )
    queue_outbox_message(
        session,
        source_message_id=source_id,
        index=0,
        to_phone=phone,
        kind="text",
        body=reminder_body,
    )
    await session.commit()
    await deliver_pending_outbox(session, source_id)
    return {"status": "reactivation_sent" if age >= timedelta(hours=24) else "ok"}


@router.post("/mobile-push-receipt", dependencies=[Depends(verify_gcp_oidc_token)])
async def handle_mobile_push_receipt(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    payload = await request.json()
    receipt_id = payload.get("receipt_id")
    user_id = payload.get("user_id")
    if not receipt_id or not user_id:
        raise HTTPException(status_code=400, detail="Invalid mobile push receipt payload")
    receipt = await MobilePushService().check_receipt(session, receipt_id, user_id)
    await session.commit()
    return {"status": "ok" if receipt else "receipt_pending"}


@router.post("/mobile-push-delivery", dependencies=[Depends(verify_gcp_oidc_token)])
async def handle_mobile_push_delivery(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    payload = await request.json()
    required = {"to_phone", "title", "body", "data"}
    if not required.issubset(payload) or not isinstance(payload.get("data"), dict):
        raise HTTPException(status_code=400, detail="Invalid mobile push delivery payload")
    result = await MobilePushService().send_to_phone(
        session,
        MobilePushMessage(
            to_phone=str(payload["to_phone"]),
            title=str(payload["title"]),
            body=str(payload["body"]),
            data=payload["data"],
            category=str(payload.get("category") or "operational"),
            priority=str(payload.get("priority") or "normal"),
            event_key=payload.get("event_key"),
            bypass_quiet_hours=True,
        ),
    )
    await session.commit()
    return {"status": "sent" if result else "skipped"}


@router.post("/mobile-weekly-digest", dependencies=[Depends(verify_gcp_oidc_token)])
async def handle_mobile_weekly_digest(
    session: AsyncSession = Depends(get_session),
) -> dict[str, int]:
    return await send_weekly_buyer_digests(session)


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
        if (
            not supplier.is_active
            or not supplier_user.is_active
            or (supplier.metadata_json or {}).get("verification_status") != "approved"
            or (supplier.metadata_json or {}).get("accepting_leads") is False
        ):
            return {"status": "skipped_inactive_supplier"}

        product = (
            (inquiry.metadata_json or {}).get("product_name")
            or (inquiry.metadata_json or {}).get("product_key")
            or (inquiry.structured_json or {}).get("product")
            or (inquiry.structured_json or {}).get("item")
            or "a hardware item"
        )
        if not settings.app_primary_channel:
            queue_outbox_message(
                session,
                source_message_id=source_id,
                index=0,
                to_phone=supplier_user.phone,
                kind="text",
                body=(
                    f"🔔 *Quote still needed · {product}*\n\n"
                    "Open the request to send your price and delivery time, or reply *decline* to pass."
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
        await dispatch_mobile_pushes(
            session,
            [
                MobilePushMessage(
                    to_phone=supplier_user.phone,
                    title="Quote reminder",
                    body=f"{product} is still waiting for your response.",
                    data={
                        "event": "supplier_quote_reminder",
                        "persona": "supplier",
                        "inquiry_id": inquiry.id,
                        "route_id": route.id,
                    },
                    event_key=f"supplier-followup:{route.id}:{route.retry_count}",
                )
            ],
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
                    InquirySupplierRoute.status.in_(
                        [
                            InquirySupplierRouteStatus.queued,
                            InquirySupplierRouteStatus.sent,
                            InquirySupplierRouteStatus.failed,
                            InquirySupplierRouteStatus.no_response,
                        ]
                    ),
                )
            )
        ).all()
        for route, _supplier, _supplier_user in open_route_rows:
            route.status = InquirySupplierRouteStatus.expired
            route.metadata_json = {
                **(route.metadata_json or {}),
                "expired_at": datetime.now(UTC).isoformat(),
            }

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
        if buyer_user and not settings.app_primary_channel:
            product = (
                (inquiry.metadata_json or {}).get("product_name")
                or (inquiry.metadata_json or {}).get("product_key")
                or (inquiry.structured_json or {}).get("product")
                or (inquiry.structured_json or {}).get("item")
                or "your hardware request"
            )
            request_code = (inquiry.metadata_json or {}).get("short_code", inquiry.id)
            buyer_body = (
                f"✅ *Quotes ready · {request_code}*\n\n"
                f"You received {quote_count} quote{'s' if quote_count != 1 else ''} for {product}. "
                "Open *My Inquiries* to compare them."
                if quote_count
                else (
                    f"⏳ *Request closed · {request_code}*\n\n"
                    f"No usable supplier quote arrived for {product}. You can submit the request again anytime."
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

        if not settings.app_primary_channel:
            for index, (_route, _supplier, supplier_user) in enumerate(open_route_rows, start=1):
                queue_outbox_message(
                    session,
                    source_message_id=source_id,
                    index=index,
                    to_phone=supplier_user.phone,
                    kind="text",
                    body=(
                        f"⏳ *Quote window closed · {(inquiry.metadata_json or {}).get('short_code', inquiry.id)}*\n\n"
                        "No further quote is needed."
                    ),
                )

        inquiry.status = InquiryStatus.buyer_reviewing if quote_count else InquiryStatus.expired
        await session.commit()
        push_messages = []
        if buyer_user:
            push_messages.append(
                MobilePushMessage(
                    to_phone=buyer_user.phone,
                    title="Quotes closed" if quote_count else "Request expired",
                    body=(
                        f"{quote_count} quote{'s are' if quote_count != 1 else ' is'} ready to compare."
                        if quote_count
                        else "No usable supplier quote arrived before this request closed."
                    ),
                    data={
                        "event": "inquiry_expired" if not quote_count else "quote_window_closed",
                        "persona": "buyer",
                        "inquiry_id": inquiry.id,
                    },
                    event_key=f"inquiry-expiry:{inquiry.id}:{'quotes' if quote_count else 'none'}",
                )
            )
        for route, _supplier, supplier_user in open_route_rows:
            push_messages.append(
                MobilePushMessage(
                    to_phone=supplier_user.phone,
                    title="Lead closed",
                    body=f"{(inquiry.metadata_json or {}).get('short_code', inquiry.id)} is no longer accepting quotes.",
                    data={
                        "event": "supplier_lead_expired",
                        "persona": "supplier",
                        "inquiry_id": inquiry.id,
                        "route_id": route.id,
                    },
                    event_key=f"supplier-lead-expired:{route.id}",
                )
            )
        await dispatch_mobile_pushes(session, push_messages)
        await deliver_pending_outbox(session, source_id)
        return {"status": "ok"}
    except HTTPException:
        raise
    except Exception as exc:
        await session.rollback()
        logger.exception("inquiry_expiry_failed", inquiry_id=inquiry_id)
        raise HTTPException(status_code=500, detail="Inquiry expiry failed") from exc
