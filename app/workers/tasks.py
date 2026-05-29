import asyncio
import re
from datetime import UTC, datetime

import httpx
import structlog
from tenacity import RetryError
from sqlalchemy import select

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.queue import aggregation_queue, supplier_queue
from app.models.conversation import Conversation
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.message_log import MessageDirection, MessageLog, MessageProviderStatus
from app.models.quote import Quote, QuoteStatus
from app.models.supplier_delivery import SupplierDelivery, SupplierDeliveryStatus
from app.models.user import Buyer, Supplier, User
from app.services.ai_service import AIService
from app.services.messages import (
    build_ambiguous_supplier_reply_message,
    build_buyer_comparison_message,
    build_supplier_inquiry_message,
)
from app.services.onboarding import WhatsAppOnboardingService
from app.services.whatsapp_client import WhatsAppClient
from app.services.workflow import InquiryWorkflowService

logger = structlog.get_logger(__name__)


def process_inbound_message(message: dict) -> None:
    # RQ entrypoint: bridge sync worker execution into async application code.
    asyncio.run(_process_inbound_message(message))


async def _process_inbound_message(message: dict) -> None:
    # Every inbound WhatsApp message first goes through onboarding/intent routing.
    logger.info(
        "process_inbound_message",
        provider_message_id=message.get("provider_message_id"),
        from_phone=message.get("from_phone"),
        message_type=message.get("message_type"),
        body_text=message.get("body_text"),
    )
    async with SessionLocal() as session:
        if await _message_already_processed(session, message):
            logger.info("skip_duplicate_inbound_message", provider_message_id=message.get("provider_message_id"))
            return

        onboarding = await WhatsAppOnboardingService().handle(session, message)
        if onboarding.handled:
            await _log_inbound_message(session, message)
            await session.commit()
            # Onboarding responses are sent from the Yaar WhatsApp account.
            if onboarding.response_interaction:
                logger.info("enqueue_onboarding_interaction", to_phone=message.get("from_phone"))
                supplier_queue.enqueue(
                    "app.workers.tasks.send_interactive_message",
                    message.get("from_phone"),
                    onboarding.response_interaction.body,
                    [button.__dict__ for button in onboarding.response_interaction.buttons or []],
                )
                return
            if onboarding.response_text:
                logger.info("enqueue_onboarding_response", to_phone=message.get("from_phone"))
                supplier_queue.enqueue("app.workers.tasks.send_buyer_message", message.get("from_phone"), onboarding.response_text)
            return

        # Onboarded suppliers replying to active requests are parsed as quotes.
        user = (await session.execute(select(User).where(User.phone_e164 == message.get("from_phone")))).scalar_one_or_none()
        if user and user.role == "buyer" and message.get("message_type") == "location":
            await _process_buyer_location(session, user, message)
            return
        if user and user.role == "supplier":
            await _process_supplier_reply(session, user, message)
            return

        # Buyer messages become inquiries, then route to matched suppliers.
        workflow = InquiryWorkflowService()
        inquiry = await workflow.ingest_buyer_message(session, message)
        if not inquiry.latitude and not inquiry.longitude and not inquiry.location:
            supplier_queue.enqueue(
                "app.workers.tasks.request_buyer_location",
                message.get("from_phone"),
                f"Got it for #{inquiry.short_code}. Please share your location so Yaar can match nearby suppliers faster. We do not use it for delivery.",
            )
            return
        if inquiry.status == InquiryStatus.needs_clarification and inquiry.clarification_question:
            # Ask only one blocking clarification before supplier fanout.
            supplier_queue.enqueue("app.workers.tasks.send_buyer_message", message.get("from_phone"), inquiry.clarification_question)
            return

        # Create quote slots, then send the inquiry to each matched supplier.
        supplier_queue.enqueue(
            "app.workers.tasks.send_buyer_message",
            message.get("from_phone"),
            f"Got it for #{inquiry.short_code}. Checking matching suppliers now.",
        )
        quotes = await workflow.create_pending_quotes(session, inquiry)
        for quote in quotes:
            supplier_queue.enqueue("app.workers.tasks.send_supplier_inquiry", quote.id)
        supplier_queue.enqueue(
            "app.workers.tasks.send_buyer_message",
            message.get("from_phone"),
            _build_routing_status(inquiry, len(quotes)),
        )


async def _process_buyer_location(session, user: User, message: dict) -> None:
    # Buyer GPS is used for supplier matching speed, not delivery.
    location = message.get("location") or {}
    buyer = (await session.execute(select(Buyer).where(Buyer.user_id == user.id))).scalar_one_or_none()
    had_same_location = False
    if buyer:
        had_same_location = _same_location(buyer.latitude, buyer.longitude, location.get("latitude"), location.get("longitude"))
        buyer.latitude = location.get("latitude")
        buyer.longitude = location.get("longitude")
        buyer.location_address = location.get("address") or location.get("name")
        buyer.default_location = buyer.location_address or buyer.default_location

    conversation = (
        await session.execute(select(Conversation).where(Conversation.user_id == user.id).order_by(Conversation.created_at.desc()))
    ).scalar_one_or_none()
    if not conversation or not conversation.active_inquiry_id:
        await _log_inbound_message(session, message, user_id=user.id, conversation_id=conversation.id if conversation else None)
        await session.commit()
        if not had_same_location:
            supplier_queue.enqueue("app.workers.tasks.send_buyer_message", user.phone_e164, "Got your location. Send your requirement to start sourcing.")
        return

    inquiry = (await session.execute(select(Inquiry).where(Inquiry.id == conversation.active_inquiry_id))).scalar_one_or_none()
    if not inquiry:
        await _log_inbound_message(session, message, user_id=user.id, conversation_id=conversation.id)
        await session.commit()
        return

    if inquiry.latitude is not None and inquiry.longitude is not None:
        await _log_inbound_message(session, message, user_id=user.id, conversation_id=conversation.id, inquiry_id=inquiry.id)
        await session.commit()
        if not _same_location(inquiry.latitude, inquiry.longitude, location.get("latitude"), location.get("longitude")):
            supplier_queue.enqueue("app.workers.tasks.send_buyer_message", user.phone_e164, "Location updated. Yaar will use this for supplier matching.")
        return

    inquiry.latitude = location.get("latitude")
    inquiry.longitude = location.get("longitude")
    inquiry.location_address = location.get("address") or location.get("name")
    inquiry.location = inquiry.location_address or inquiry.location
    inquiry.extracted_json = {
        **(inquiry.extracted_json or {}),
        "latitude": inquiry.latitude,
        "longitude": inquiry.longitude,
        "location_address": inquiry.location_address,
        "location": inquiry.location,
    }
    inquiry.status = InquiryStatus.matching
    await _log_inbound_message(session, message, user_id=user.id, conversation_id=conversation.id, inquiry_id=inquiry.id)
    await session.commit()

    supplier_queue.enqueue(
        "app.workers.tasks.send_buyer_message",
        user.phone_e164,
        f"Got it for #{inquiry.short_code}. Checking nearby matching suppliers now.",
    )
    quotes = await InquiryWorkflowService().create_pending_quotes(session, inquiry)
    for quote in quotes:
        supplier_queue.enqueue("app.workers.tasks.send_supplier_inquiry", quote.id)
    supplier_queue.enqueue("app.workers.tasks.send_buyer_message", user.phone_e164, _build_routing_status(inquiry, len(quotes)))


async def _message_already_processed(session, message: dict) -> bool:
    provider_message_id = message.get("provider_message_id")
    if not provider_message_id:
        return False
    existing = (
        await session.execute(select(MessageLog.id).where(MessageLog.provider_message_id == provider_message_id))
    ).scalar_one_or_none()
    return existing is not None


async def _log_inbound_message(
    session,
    message: dict,
    user_id: str | None = None,
    conversation_id: str | None = None,
    inquiry_id: str | None = None,
) -> None:
    provider_message_id = message.get("provider_message_id")
    if provider_message_id and await _message_already_processed(session, message):
        return
    session.add(
        MessageLog(
            direction=MessageDirection.inbound,
            provider_message_id=provider_message_id,
            provider_status=MessageProviderStatus.received,
            from_phone=message.get("from_phone"),
            user_id=user_id,
            conversation_id=conversation_id,
            inquiry_id=inquiry_id,
            message_type=message.get("message_type", "text"),
            body_text=message.get("body_text"),
            payload_json=message.get("raw", {}),
        )
    )


def _same_location(
    old_lat: float | None,
    old_lon: float | None,
    new_lat: float | None,
    new_lon: float | None,
) -> bool:
    if None in {old_lat, old_lon, new_lat, new_lon}:
        return False
    return abs(old_lat - new_lat) < 0.000001 and abs(old_lon - new_lon) < 0.000001


def _build_routing_status(inquiry: Inquiry, supplier_count: int) -> str:
    # Buyer-facing progress update that replaces fake loading animations.
    if supplier_count <= 0:
        return (
            f"I could not find matching suppliers for #{inquiry.short_code} yet. "
            "Yaar will keep this inquiry open while we improve the match."
        )
    supplier_word = "supplier" if supplier_count == 1 else "suppliers"
    return (
        f"Sent #{inquiry.short_code} to {supplier_count} matching {supplier_word}. "
        "I will share quotes here as they come in."
    )


async def _process_supplier_reply(session, user: User, message: dict) -> None:
    # Match this supplier's latest pending quote and parse the reply into structured fields.
    supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
    if not supplier:
        return
    if await _handle_supplier_command(session, supplier, user, message):
        return

    delivery = await _resolve_supplier_delivery(session, supplier, message)
    if not delivery:
        return
    if delivery.status == SupplierDeliveryStatus.ambiguous:
        await session.commit()
        return

    quote = (await session.execute(select(Quote).where(Quote.id == delivery.quote_id))).scalar_one_or_none()
    if not quote:
        return

    inquiry = (await session.execute(select(Inquiry).where(Inquiry.id == quote.inquiry_id))).scalar_one()
    # Gemini extracts price, stock, ETA, and MOQ from messy supplier WhatsApp text.
    extracted = await AIService().extract_quote(message.get("body_text") or "", inquiry.extracted_json)
    quote.raw_text = message.get("body_text")
    quote.status = QuoteStatus.received if extracted.confidence >= 0.45 else QuoteStatus.invalid
    quote.price_per_unit = extracted.price_per_unit
    quote.total_price = extracted.total_price
    quote.currency = extracted.currency
    quote.stock_available = extracted.stock_available
    quote.available_quantity = extracted.available_quantity
    quote.eta_hours = extracted.eta_hours
    quote.minimum_order_quantity = extracted.minimum_order_quantity
    quote.notes = extracted.notes
    quote.parse_confidence = extracted.confidence
    quote.parsed_json = extracted.model_dump()
    delivery.status = SupplierDeliveryStatus.replied
    delivery.replied_at = datetime.now(UTC)
    inquiry.status = InquiryStatus.collecting_quotes

    session.add(
        # Keep raw supplier reply linked to the quote for audit/debugging.
        MessageLog(
            direction=MessageDirection.inbound,
            provider_message_id=message.get("provider_message_id"),
            from_phone=message.get("from_phone"),
            user_id=user.id,
            inquiry_id=inquiry.id,
            quote_id=quote.id,
            message_type=message.get("message_type", "text"),
            body_text=message.get("body_text"),
            payload_json=message.get("raw", {}),
        )
    )
    await session.commit()
    supplier_queue.enqueue(
        "app.workers.tasks.send_buyer_message",
        user.phone_e164,
        f"Quote received for #{delivery.short_code}.",
    )
    # Auto-forward a refreshed buyer comparison after each valid supplier quote.
    aggregation_queue.enqueue("app.workers.tasks.aggregate_quotes", inquiry.id)


async def _handle_supplier_command(session, supplier: Supplier, user: User, message: dict) -> bool:
    # Supplier can control request load directly from WhatsApp.
    body = (message.get("body_text") or "").strip().lower()
    if body == "pause":
        supplier.status = "paused"
        await _log_inbound_message(session, message, user_id=user.id)
        await session.commit()
        supplier_queue.enqueue("app.workers.tasks.send_buyer_message", user.phone_e164, "Paused. Yaar will stop sending new requests to you.")
        return True
    if body == "resume":
        supplier.status = "active"
        await _log_inbound_message(session, message, user_id=user.id)
        await session.commit()
        supplier_queue.enqueue("app.workers.tasks.send_buyer_message", user.phone_e164, "Resumed. Yaar can send matching requests to you again.")
        return True
    if body == "status":
        await _log_inbound_message(session, message, user_id=user.id)
        await session.commit()
        supplier_queue.enqueue("app.workers.tasks.send_buyer_message", user.phone_e164, f"Supplier status: {supplier.status}.")
        return True
    return False


async def _resolve_supplier_delivery(session, supplier: Supplier, message: dict) -> SupplierDelivery | None:
    # Prefer explicit #YQ-XXXX code; fall back to latest open request only when unambiguous.
    body = message.get("body_text") or ""
    short_code = _extract_request_code(body)
    open_statuses = [
        SupplierDeliveryStatus.pending,
        SupplierDeliveryStatus.sent,
        SupplierDeliveryStatus.delivered,
        SupplierDeliveryStatus.ambiguous,
    ]
    if short_code:
        delivery = (
            await session.execute(
                select(SupplierDelivery)
                .where(
                    SupplierDelivery.supplier_id == supplier.id,
                    SupplierDelivery.short_code == short_code,
                    SupplierDelivery.status.in_(open_statuses),
                )
                .order_by(SupplierDelivery.created_at.desc())
            )
        ).scalar_one_or_none()
        if delivery:
            return delivery
        user = (await session.execute(select(User).where(User.id == supplier.user_id))).scalar_one()
        await session.commit()
        supplier_queue.enqueue(
            "app.workers.tasks.send_buyer_message",
            user.phone_e164,
            f"I couldn't find open request #{short_code}. Please check the Yaar request code and resend the quote.",
        )
        return None

    deliveries = list(
        (
            await session.execute(
                select(SupplierDelivery)
                .where(SupplierDelivery.supplier_id == supplier.id, SupplierDelivery.status.in_(open_statuses))
                .order_by(SupplierDelivery.created_at.desc())
            )
        ).scalars().all()
    )
    if len(deliveries) == 1:
        return deliveries[0]
    if len(deliveries) > 1:
        inquiries = list(
            (
                await session.execute(
                    select(Inquiry).where(Inquiry.id.in_([delivery.inquiry_id for delivery in deliveries]))
                )
            ).scalars().all()
        )
        for delivery in deliveries:
            delivery.status = SupplierDeliveryStatus.ambiguous
        await session.commit()
        user = (await session.execute(select(User).where(User.id == supplier.user_id))).scalar_one()
        supplier_queue.enqueue(
            "app.workers.tasks.send_buyer_message",
            user.phone_e164,
            build_ambiguous_supplier_reply_message(inquiries),
        )
    return None


def _extract_request_code(text: str) -> str | None:
    match = re.search(r"#?\b(YQ-[A-Z0-9]{6})\b", text.upper())
    return match.group(1) if match else None


def send_supplier_inquiry(quote_id: str) -> None:
    # RQ entrypoint for supplier fanout messages.
    asyncio.run(_send_supplier_inquiry(quote_id))


async def _send_supplier_inquiry(quote_id: str) -> None:
    # Load quote, inquiry, and supplier phone before sending from Yaar's WhatsApp.
    async with SessionLocal() as session:
        quote = (await session.execute(select(Quote).where(Quote.id == quote_id))).scalar_one()
        inquiry = (await session.execute(select(Inquiry).where(Inquiry.id == quote.inquiry_id))).scalar_one()
        supplier = (await session.execute(select(Supplier).where(Supplier.id == quote.supplier_id))).scalar_one()
        user = (await session.execute(select(User).where(User.id == supplier.user_id))).scalar_one()
        delivery = (
            await session.execute(select(SupplierDelivery).where(SupplierDelivery.id == quote.supplier_delivery_id))
        ).scalar_one_or_none()

        message = build_supplier_inquiry_message(inquiry)
        # WhatsAppClient owns retries for transient Graph API failures.
        response = await WhatsAppClient().send_text(user.phone_e164, message)
        provider_message_id = response.get("messages", [{}])[0].get("id")
        if delivery:
            delivery.status = SupplierDeliveryStatus.sent
            delivery.outbound_message_id = provider_message_id
            delivery.sent_at = datetime.now(UTC)
        session.add(
            MessageLog(
                direction=MessageDirection.outbound,
                provider_message_id=provider_message_id,
                provider_status=MessageProviderStatus.sent,
                to_phone=user.phone_e164,
                user_id=user.id,
                inquiry_id=inquiry.id,
                quote_id=quote.id,
                body_text=message,
                payload_json=response,
            )
        )
        await session.commit()


def send_buyer_message(to_phone: str, body: str) -> None:
    # Generic outbound helper for buyer prompts and onboarding replies.
    asyncio.run(_send_buyer_message(to_phone, body))


async def _send_buyer_message(to_phone: str, body: str) -> None:
    # Send text through Yaar's WhatsApp account and store the provider response.
    logger.info("send_buyer_message", to_phone=to_phone, body_preview=body[:80])
    response = await WhatsAppClient().send_text(to_phone, body)
    logger.info("send_buyer_message_ok", to_phone=to_phone, response=response)
    async with SessionLocal() as session:
        session.add(
            MessageLog(
                direction=MessageDirection.outbound,
                provider_message_id=response.get("messages", [{}])[0].get("id"),
                provider_status=MessageProviderStatus.sent,
                to_phone=to_phone,
                body_text=body,
                payload_json=response,
            )
        )
        await session.commit()


def send_interactive_message(to_phone: str, body: str, buttons: list[dict]) -> None:
    # RQ entrypoint for WhatsApp button messages.
    asyncio.run(_send_interactive_message(to_phone, body, buttons))


async def _send_interactive_message(to_phone: str, body: str, buttons: list[dict]) -> None:
    from app.schemas.interaction import ReplyButton

    reply_buttons = [ReplyButton(**button) for button in buttons]
    logger.info("send_interactive_message", to_phone=to_phone, body_preview=body[:80])
    try:
        response = await WhatsAppClient().send_reply_buttons(to_phone, body, reply_buttons)
        message_type = "interactive"
        error_message = None
    except RetryError as exc:
        # If buttons are rejected by the test number/API, fall back to typed options.
        error_message = _describe_http_failure(exc)
        logger.warning("interactive_message_failed_falling_back_to_text", to_phone=to_phone, error=error_message)
        fallback = body + "\n\n" + "\n".join(
            f"Reply {idx + 1} for {button.title}" for idx, button in enumerate(reply_buttons)
        )
        response = await WhatsAppClient().send_text(to_phone, fallback)
        message_type = "text"
    async with SessionLocal() as session:
        session.add(
            MessageLog(
                direction=MessageDirection.outbound,
                provider_message_id=response.get("messages", [{}])[0].get("id"),
                provider_status=MessageProviderStatus.sent,
                to_phone=to_phone,
                body_text=body,
                message_type=message_type,
                payload_json=response,
                error_message=error_message,
            )
        )
        await session.commit()


def request_buyer_location(to_phone: str, body: str) -> None:
    # RQ entrypoint for WhatsApp location request buttons.
    asyncio.run(_request_buyer_location(to_phone, body))


async def _request_buyer_location(to_phone: str, body: str) -> None:
    # Use WhatsApp's native location request where supported.
    try:
        response = await WhatsAppClient().request_location(to_phone, body)
        message_type = "location_request"
        provider_status = MessageProviderStatus.sent
        error_message = None
    except RetryError as exc:
        # Some test numbers/API versions reject native location request messages.
        # Fall back to plain text so the buyer can manually share WhatsApp location.
        error_message = _describe_http_failure(exc)
        logger.warning("request_location_failed_falling_back_to_text", to_phone=to_phone, error=error_message)
        fallback_body = (
            f"{body}\n\n"
            "If the location button does not appear, tap attachment > Location in WhatsApp and share your current area."
        )
        response = await WhatsAppClient().send_text(to_phone, fallback_body)
        message_type = "text"
        provider_status = MessageProviderStatus.sent
    async with SessionLocal() as session:
        session.add(
            MessageLog(
                direction=MessageDirection.outbound,
                provider_message_id=response.get("messages", [{}])[0].get("id"),
                provider_status=provider_status,
                to_phone=to_phone,
                body_text=body,
                message_type=message_type,
                payload_json=response,
                error_message=error_message,
            )
        )
        await session.commit()


def _describe_http_failure(exc: RetryError) -> str:
    # Pull Meta's JSON error body out of the retry wrapper when available.
    cause = exc.last_attempt.exception()
    if isinstance(cause, httpx.HTTPStatusError):
        return cause.response.text
    return str(cause)


def aggregate_quotes(inquiry_id: str) -> None:
    # RQ entrypoint for buyer quote comparison updates.
    asyncio.run(_aggregate_quotes(inquiry_id))


async def _aggregate_quotes(inquiry_id: str) -> None:
    # Local MVP behavior is automatic quote forwarding.
    if settings.quote_forwarding_mode != "automatic":
        return

    async with SessionLocal() as session:
        # Build the latest comparison from all received quotes.
        inquiry = (await session.execute(select(Inquiry).where(Inquiry.id == inquiry_id))).scalar_one()
        quotes = list((await session.execute(select(Quote).where(Quote.inquiry_id == inquiry_id))).scalars().all())
        received = [quote for quote in quotes if quote.status == QuoteStatus.received]
        if not received:
            # Do not message the buyer until at least one supplier quote is parseable.
            return

        # Buyer phone is resolved through the buyer profile linked to the inquiry.
        buyer_phone = (
            await session.execute(
                select(User.phone_e164)
                .join_from(User, Buyer)
                .where(Buyer.id == inquiry.buyer_id)
            )
        ).scalar_one()
        body = build_buyer_comparison_message(inquiry, received)
        # Buyer receives masked options from Yaar, not direct supplier messages.
        await WhatsAppClient().send_text(buyer_phone, body)
        inquiry.status = InquiryStatus.summarized
        await session.commit()


def expire_old_quotes() -> None:
    # RQ entrypoint for periodic quote/inquiry expiry.
    asyncio.run(_expire_old_quotes())


async def _expire_old_quotes() -> None:
    # Maintenance task keeps stale pending quotes from staying active forever.
    async with SessionLocal() as session:
        now = datetime.now(UTC)
        quotes = (
            await session.execute(select(Quote).where(Quote.status == QuoteStatus.pending, Quote.expires_at < now))
        ).scalars().all()
        for quote in quotes:
            quote.status = QuoteStatus.expired
        inquiries = (
            await session.execute(select(Inquiry).where(Inquiry.status == InquiryStatus.collecting_quotes, Inquiry.expires_at < now))
        ).scalars().all()
        for inquiry in inquiries:
            inquiry.status = InquiryStatus.expired
        await session.commit()
