import asyncio

import httpx
import structlog
from sqlalchemy import select
from tenacity import RetryError

from app.core.database import SessionLocal
from app.core.config import settings
from app.core.phone import normalize_phone
from app.core.queue import outbound_queue
from app.models.message_log import MessageDirection, MessageLog, MessageProviderStatus
from app.schemas.interaction import ListRow, ReplyButton
from app.services.workflow_orchestrator import OutboundMessage, WorkflowOrchestrator, WorkflowResult
from app.services.whatsapp_client import WhatsAppClient
from app.services.mobile_push import MobilePushMessage, MobilePushService
from app.services.whatsapp_window import WhatsAppWindowClosedError, send_window_safe
from app.cloud.cloud_tasks_service import CloudTasksService

logger = structlog.get_logger(__name__)


def process_inbound_message(message: dict) -> None:
    # RQ entrypoint: bridge sync worker execution into async application code.
    asyncio.run(_process_inbound_message(message))


async def _process_inbound_message(message: dict) -> None:
    # The worker delegates business decisions to the production workflow orchestrator.
    logger.info(
        "process_inbound_message",
        provider_message_id=message.get("provider_message_id"),
        from_phone=message.get("from_phone"),
        message_type=message.get("message_type"),
        body_text=message.get("body_text"),
    )
    async with SessionLocal() as session:
        if await _message_already_processed(session, message):
            if (
                not settings.app_primary_channel
                and message.get("provider_message_id")
                and message.get("from_phone")
            ):
                CloudTasksService().schedule_whatsapp_window_reminder(
                    message["from_phone"],
                    message["provider_message_id"],
                )
            logger.info("skip_duplicate_inbound_message", provider_message_id=message.get("provider_message_id"))
            return

        workflow = await WorkflowOrchestrator().handle_inbound_message(session, message)
        await _log_inbound_message(session, message)
        await session.commit()

        if not workflow.handled:
            return

        _enqueue_extra_outbound_messages(workflow)
        _enqueue_mobile_push_messages(workflow)
        if (
            not settings.app_primary_channel
            and message.get("provider_message_id")
            and message.get("from_phone")
        ):
            CloudTasksService().schedule_whatsapp_window_reminder(
                message["from_phone"],
                message["provider_message_id"],
            )

        if workflow.response_interaction:
            interaction = workflow.response_interaction
            if interaction.cta_url:
                outbound_queue.enqueue(
                    "app.workers.tasks.send_cta_url_message",
                    message.get("from_phone"),
                    interaction.body,
                    interaction.cta_label,
                    interaction.cta_url,
                )
                return
            outbound_queue.enqueue(
                "app.workers.tasks.send_interactive_message",
                message.get("from_phone"),
                interaction.body,
                [button.__dict__ for button in interaction.buttons or []],
                [row.__dict__ for row in interaction.rows or []],
                interaction.list_button_text,
            )
            return

        if workflow.response_location_request:
            outbound_queue.enqueue(
                "app.workers.tasks.send_location_request",
                message.get("from_phone"),
                workflow.response_location_request,
            )
            return

        if workflow.response_text:
            outbound_queue.enqueue(
                "app.workers.tasks.send_buyer_message",
                message.get("from_phone"),
                workflow.response_text,
            )


def _enqueue_extra_outbound_messages(workflow: WorkflowResult) -> None:
    # Fanout messages let one inbound buyer/supplier event notify the other side.
    for outbound in workflow.extra_outbound_messages or []:
        _enqueue_outbound_message(outbound)


def _enqueue_mobile_push_messages(workflow: WorkflowResult) -> None:
    for push in workflow.mobile_push_messages or []:
        outbound_queue.enqueue(
            "app.workers.tasks.send_mobile_push",
            push.to_phone,
            push.title,
            push.body,
            push.data,
            push.category,
            push.priority,
            push.event_key,
        )


def send_mobile_push(
    to_phone: str,
    title: str,
    body: str,
    data: dict,
    category: str = "operational",
    priority: str = "normal",
    event_key: str | None = None,
) -> None:
    asyncio.run(_send_mobile_push(to_phone, title, body, data, category, priority, event_key))


async def _send_mobile_push(
    to_phone: str,
    title: str,
    body: str,
    data: dict,
    category: str,
    priority: str,
    event_key: str | None,
) -> None:
    to_phone = normalize_phone(to_phone, settings.default_country_code)
    async with SessionLocal() as session:
        await MobilePushService().send_to_phone(
            session,
            MobilePushMessage(
                to_phone=to_phone,
                title=title,
                body=body,
                data=data,
                category=category,
                priority=priority,
                event_key=event_key,
            ),
        )
        await session.commit()


def _enqueue_outbound_message(outbound: OutboundMessage) -> None:
    # Use the same outbound workers for buyer and supplier messages.
    if outbound.location_request:
        outbound_queue.enqueue("app.workers.tasks.send_location_request", outbound.to_phone, outbound.body)
        return
    if outbound.interaction:
        interaction = outbound.interaction
        if interaction.cta_url:
            outbound_queue.enqueue(
                "app.workers.tasks.send_cta_url_message",
                outbound.to_phone,
                interaction.body,
                interaction.cta_label,
                interaction.cta_url,
            )
            return
        outbound_queue.enqueue(
            "app.workers.tasks.send_interactive_message",
            outbound.to_phone,
            interaction.body,
            [button.__dict__ for button in interaction.buttons or []],
            [row.__dict__ for row in interaction.rows or []],
            interaction.list_button_text,
        )
        return
    outbound_queue.enqueue("app.workers.tasks.send_buyer_message", outbound.to_phone, outbound.body)


def send_cta_url_message(to_phone: str, body: str, button_text: str, url: str) -> None:
    # RQ entrypoint for a native WhatsApp website CTA.
    asyncio.run(_send_cta_url_message(to_phone, body, button_text, url))


async def _send_cta_url_message(to_phone: str, body: str, button_text: str, url: str) -> None:
    to_phone = normalize_phone(to_phone, settings.default_country_code)
    # A visible URL fallback keeps the policy reachable if Meta rejects the CTA type.
    logger.info("send_cta_url_message", to_phone=to_phone, url=url)
    try:
        response = await WhatsAppClient().send_cta_url(to_phone, body, button_text, url)
        provider_status = MessageProviderStatus.sent
        provider_message_id = response.get("messages", [{}])[0].get("id")
        error_message = None
        message_type = "interactive_cta_url"
    except RetryError as exc:
        cta_error = _describe_http_failure(exc)
        fallback = f"{body}\n\n{button_text}: {url}"
        try:
            response = await WhatsAppClient().send_text(to_phone, fallback)
            provider_status = MessageProviderStatus.sent
            provider_message_id = response.get("messages", [{}])[0].get("id")
            error_message = None
            message_type = "text"
        except RetryError as fallback_exc:
            response = {
                "error": _describe_http_failure(fallback_exc),
                "interactive_error": cta_error,
            }
            provider_status = MessageProviderStatus.failed
            provider_message_id = None
            error_message = response["error"]
            message_type = "text"

    async with SessionLocal() as session:
        session.add(
            MessageLog(
                direction=MessageDirection.outbound,
                provider_message_id=provider_message_id,
                provider_status=provider_status,
                to_phone=to_phone,
                body_text=body,
                message_type=message_type,
                payload_json=response,
                error_message=error_message,
            )
        )
        await session.commit()


def send_location_request(to_phone: str, body: str) -> None:
    # RQ entrypoint for WhatsApp current-location requests.
    asyncio.run(_send_location_request(to_phone, body))


async def _send_location_request(to_phone: str, body: str) -> None:
    to_phone = normalize_phone(to_phone, settings.default_country_code)
    # Fall back to text if Meta rejects native location request messages.
    logger.info("send_location_request", to_phone=to_phone, body_preview=body[:80])
    try:
        response = await WhatsAppClient().request_location(to_phone, body)
        provider_status = MessageProviderStatus.sent
        provider_message_id = response.get("messages", [{}])[0].get("id")
        error_message = None
        message_type = "location_request"
    except RetryError as exc:
        error_message = _describe_http_failure(exc)
        fallback = f"{body}\n\nHow to send it:\n1. Tap attach/paperclip or +\n2. Tap Location\n3. Tap Send your current location"
        try:
            response = await WhatsAppClient().send_text(to_phone, fallback)
            provider_status = MessageProviderStatus.sent
            provider_message_id = response.get("messages", [{}])[0].get("id")
            message_type = "text"
        except RetryError as fallback_exc:
            response = {"error": _describe_http_failure(fallback_exc), "location_request_error": error_message}
            provider_status = MessageProviderStatus.failed
            provider_message_id = None
            error_message = response["error"]
            message_type = "text"

    async with SessionLocal() as session:
        session.add(
            MessageLog(
                direction=MessageDirection.outbound,
                provider_message_id=provider_message_id,
                provider_status=provider_status,
                to_phone=to_phone,
                body_text=body,
                message_type=message_type,
                payload_json=response,
                error_message=error_message,
            )
        )
        await session.commit()


def send_buyer_message(to_phone: str, body: str) -> None:
    # Generic outbound helper for WhatsApp text replies from Yaar.
    asyncio.run(_send_buyer_message(to_phone, body))


async def _send_buyer_message(to_phone: str, body: str) -> None:
    to_phone = normalize_phone(to_phone, settings.default_country_code)
    # Store failures instead of crashing the worker, especially when Meta tokens expire.
    logger.info("send_buyer_message", to_phone=to_phone, body_preview=body[:80])
    async with SessionLocal() as session:
        client = WhatsAppClient()
        try:
            response, used_template = await send_window_safe(
                session,
                client,
                to_phone,
                body,
                lambda: client.send_text(to_phone, body),
            )
            provider_status = MessageProviderStatus.sent
            provider_message_id = response.get("messages", [{}])[0].get("id")
            error_message = None
            message_type = "template" if used_template else "text"
            logger.info("send_buyer_message_ok", to_phone=to_phone, response=response)
        except (RetryError, WhatsAppWindowClosedError) as exc:
            response = {"error": _describe_http_failure(exc) if isinstance(exc, RetryError) else str(exc)}
            provider_status = MessageProviderStatus.failed
            provider_message_id = None
            error_message = response["error"]
            message_type = "template" if isinstance(exc, WhatsAppWindowClosedError) else "text"
            logger.warning("send_buyer_message_failed", to_phone=to_phone, error=error_message)
        session.add(
            MessageLog(
                direction=MessageDirection.outbound,
                provider_message_id=provider_message_id,
                provider_status=provider_status,
                to_phone=to_phone,
                body_text=body,
                message_type=message_type,
                payload_json=response,
                error_message=error_message,
            )
        )
        await session.commit()


def send_interactive_message(
    to_phone: str,
    body: str,
    buttons: list[dict],
    rows: list[dict] | None = None,
    list_button_text: str = "Choose",
) -> None:
    # RQ entrypoint for WhatsApp button/list messages.
    asyncio.run(_send_interactive_message(to_phone, body, buttons, rows or [], list_button_text))


async def _send_interactive_message(
    to_phone: str,
    body: str,
    buttons: list[dict],
    rows: list[dict],
    list_button_text: str,
) -> None:
    to_phone = normalize_phone(to_phone, settings.default_country_code)
    # Send native WhatsApp controls, then fall back to plain text if Meta rejects them.
    reply_buttons = [ReplyButton(**button) for button in buttons]
    list_rows = [ListRow(**row) for row in rows]
    logger.info("send_interactive_message", to_phone=to_phone, body_preview=body[:80])

    async with SessionLocal() as session:
        client = WhatsAppClient()
        async def send_interaction() -> dict:
            if list_rows:
                return await client.send_list(to_phone, body, list_button_text, list_rows)
            return await client.send_reply_buttons(to_phone, body, reply_buttons)

        try:
            response, used_template = await send_window_safe(
                session,
                client,
                to_phone,
                body,
                send_interaction,
            )
            message_type = "template" if used_template else ("interactive_list" if list_rows else "interactive_button")
            provider_status = MessageProviderStatus.sent
            error_message = None
        except WhatsAppWindowClosedError as exc:
            response = {"error": str(exc)}
            provider_status = MessageProviderStatus.failed
            message_type = "template"
            error_message = str(exc)
        except RetryError as exc:
            error_message = _describe_http_failure(exc)
            logger.warning("interactive_message_failed_falling_back_to_text", to_phone=to_phone, error=error_message)
            fallback = _interactive_fallback_text(body, reply_buttons, list_rows)
            try:
                response = await client.send_text(to_phone, fallback)
                provider_status = MessageProviderStatus.sent
                message_type = "text"
            except RetryError as fallback_exc:
                response = {"error": _describe_http_failure(fallback_exc), "interactive_error": error_message}
                provider_status = MessageProviderStatus.failed
                message_type = "text"
                error_message = response["error"]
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


async def _message_already_processed(session, message: dict) -> bool:
    # Meta can retry webhooks; provider_message_id makes inbound handling idempotent.
    provider_message_id = message.get("provider_message_id")
    if not provider_message_id:
        return False
    existing = (
        await session.execute(
            select(MessageLog.id).where(
                MessageLog.provider_message_id == provider_message_id,
                MessageLog.direction == MessageDirection.inbound,
            )
        )
    ).scalar_one_or_none()
    return existing is not None


async def _log_inbound_message(session, message: dict) -> None:
    # Keep inbound auditability for replay, support, and compliance review.
    session.add(
        MessageLog(
            direction=MessageDirection.inbound,
            provider_message_id=message.get("provider_message_id"),
            provider_status=MessageProviderStatus.received,
            from_phone=normalize_phone(message.get("from_phone"), settings.default_country_code),
            source_environment=message.get("routing_environment") or settings.app_env,
            message_type=message.get("message_type") or "unknown",
            body_text=message.get("body_text"),
            payload_json=message.get("raw") or {},
            processed=True,
        )
    )


def _interactive_fallback_text(body: str, buttons: list[ReplyButton], rows: list[ListRow]) -> str:
    # Plain text fallback keeps WhatsApp usable if interactive controls fail.
    choices = [_typed_choice(button.id, button.title) for button in buttons]
    choices.extend(_typed_choice(row.id, row.title) for row in rows)
    return body if not choices else f"{body}\n\n" + "\n".join(choices)


def _typed_choice(choice_id: str, title: str) -> str:
    # Use stable words instead of numeric replies so fallback choices remain readable.
    typed_aliases = {
        "main_help": "help",
        "help": "help",
        "help_about": "about",
        "main_feedback": "feedback",
        "main_language": "language",
        "main_menu": "hi",
        "buyer_start": "buy",
        "supplier_start": "supply",
        "supplier_pending": "inbox",
        "confirm_inquiry": "confirm",
        "edit_inquiry": "edit",
        "cancel_inquiry": "cancel",
        "lang_en": "english",
        "lang_hi": "hindi",
        "lang_gu": "gujarati",
    }
    alias = typed_aliases.get(choice_id, choice_id)
    return f"Type {alias} for {title}"


def _describe_http_failure(exc: RetryError) -> str:
    # Pull Meta's JSON error body out of tenacity's retry wrapper when available.
    cause = exc.last_attempt.exception()
    if isinstance(cause, httpx.HTTPStatusError):
        return cause.response.text
    return str(cause)
