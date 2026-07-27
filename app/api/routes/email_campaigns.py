import asyncio
import json
import re
import secrets
import time
from collections import defaultdict, deque
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.admin import check_admin_auth
from app.cloud.cloud_tasks_service import CloudTasksService
from app.core.config import settings
from app.core.database import get_session
from app.core.gcp_auth import verify_gcp_oidc_token
from app.models.audit import AuditLog
from app.models.email_campaign import (
    EmailCampaign,
    EmailCampaignRecipient,
    EmailDeliveryEvent,
    WaitlistContact,
)
from app.services.email_campaigns import (
    render_campaign_email,
    send_resend_email,
    verify_resend_webhook,
    verify_unsubscribe_token,
    webhook_event_time,
)


router = APIRouter()
logger = structlog.get_logger(__name__)
EMAIL_RE = re.compile(r"^[^@\s]{1,128}@[^@\s]{1,190}\.[^@\s]{2,63}$")
_join_attempts: dict[str, deque[float]] = defaultdict(deque)
_join_lock = asyncio.Lock()


def _clean_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) > 320 or not EMAIL_RE.fullmatch(email):
        raise ValueError("Enter a valid email address")
    return email


def _require_production_admin() -> None:
    if settings.app_env == "staging":
        raise HTTPException(status_code=403, detail="Email campaigns are production-only")


def _require_delivery_enabled() -> None:
    _require_production_admin()
    if not settings.email_campaigns_enabled:
        raise HTTPException(status_code=503, detail="Email delivery is not configured")


class WaitlistJoinRequest(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    email: str = Field(min_length=3, max_length=320)
    whatsapp: str = Field(min_length=8, max_length=24)
    website: str | None = Field(default=None, max_length=200)
    email_consent: bool = True

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _clean_email(value)


class CampaignDraftRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    subject: str = Field(min_length=2, max_length=240)
    preview_text: str | None = Field(default=None, max_length=240)
    headline: str = Field(default="Yaar update", min_length=2, max_length=240)
    body_text: str = Field(default="View this email in an HTML-capable client.", max_length=100_000)
    cta_label: str | None = Field(default=None, max_length=80)
    cta_url: str | None = Field(default=None, max_length=2000)
    design_json: dict[str, Any] | None = None
    html_body: str | None = Field(default=None, max_length=1_000_000)
    plain_text: str | None = Field(default=None, max_length=100_000)

    @field_validator("cta_url")
    @classmethod
    def validate_cta_url(cls, value: str | None) -> str | None:
        if value and not value.startswith(("https://", "http://")):
            raise ValueError("CTA URL must start with https:// or http://")
        return value

    @field_validator("html_body")
    @classmethod
    def validate_html_body(cls, value: str | None) -> str | None:
        if not value:
            return value
        lowered = value.lower()
        blocked = ("<script", "<iframe", "<object", "<embed", "<form", "javascript:")
        if any(token in lowered for token in blocked):
            raise ValueError("Email HTML contains blocked active content")
        return value

    @field_validator("design_json")
    @classmethod
    def validate_design_size(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is not None and len(json.dumps(value)) > 2_000_000:
            raise ValueError("Email design is too large")
        return value


class CampaignTestRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _clean_email(value)


class CampaignLaunchRequest(BaseModel):
    confirmation: str
    contact_ids: list[str] = Field(min_length=1, max_length=5000)


async def _enqueue_recipients(recipients: list[EmailCampaignRecipient]) -> int:
    task_service = CloudTasksService()
    semaphore = asyncio.Semaphore(10)

    async def enqueue(recipient: EmailCampaignRecipient) -> bool:
        async with semaphore:
            try:
                await asyncio.to_thread(task_service.schedule_email_recipient, recipient.id)
                return True
            except Exception:
                return False

    results = await asyncio.gather(*(enqueue(recipient) for recipient in recipients))
    return results.count(False)


async def _finalize_campaign_if_done(
    session: AsyncSession,
    campaign: EmailCampaign,
) -> None:
    pending = (
        await session.execute(
            select(func.count())
            .select_from(EmailCampaignRecipient)
            .where(
                EmailCampaignRecipient.campaign_id == campaign.id,
                EmailCampaignRecipient.status.in_(["queued", "retry"]),
            )
        )
    ).scalar_one()
    if pending:
        return
    failed = (
        await session.execute(
            select(func.count())
            .select_from(EmailCampaignRecipient)
            .where(
                EmailCampaignRecipient.campaign_id == campaign.id,
                EmailCampaignRecipient.status == "failed",
            )
        )
    ).scalar_one()
    campaign.status = "completed_with_errors" if failed else "completed"
    campaign.completed_at = datetime.now(UTC)


async def _check_join_rate_limit(request: Request, email: str) -> None:
    client_ip = request.client.host if request.client else "unknown"
    rate_limit_key = f"{client_ip}:{email}"
    now = time.monotonic()
    async with _join_lock:
        attempts = _join_attempts[rate_limit_key]
        cutoff = now - 3600
        while attempts and attempts[0] < cutoff:
            attempts.popleft()
        if len(attempts) >= 10:
            raise HTTPException(status_code=429, detail="Too many signup attempts")
        attempts.append(now)


@router.post("/api/v1/waitlist/join")
async def join_waitlist(
    request: Request,
    payload: WaitlistJoinRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    await _check_join_rate_limit(request, payload.email)
    if payload.website:
        return {"accepted": True}
    existing = (
        await session.execute(select(WaitlistContact).where(WaitlistContact.email == payload.email))
    ).scalar_one_or_none()
    if existing:
        return {
            "already_joined": True,
            "position": existing.position,
            "total_count": (
                await session.execute(select(func.count()).select_from(WaitlistContact))
            ).scalar_one(),
        }
    await session.execute(text("SELECT pg_advisory_xact_lock(904982772027)"))
    next_position = (
        await session.execute(select(func.coalesce(func.max(WaitlistContact.position), 0) + 1))
    ).scalar_one()
    contact = WaitlistContact(
        id=str(uuid4()),
        email=payload.email,
        name=payload.name.strip() if payload.name else None,
        position=next_position,
        role="seeker",
        meta={"whatsapp": payload.whatsapp.strip()},
        created_at=datetime.now(UTC),
        email_consent=payload.email_consent,
        consent_source="waitlist_form",
        consent_at=datetime.now(UTC) if payload.email_consent else None,
        email_status="active",
    )
    session.add(contact)
    await session.commit()
    total = (
        await session.execute(select(func.count()).select_from(WaitlistContact))
    ).scalar_one()
    return {"position": contact.position, "total_count": total}


@router.get("/api/v1/waitlist/count")
async def waitlist_count(session: AsyncSession = Depends(get_session)) -> dict[str, int]:
    total = (
        await session.execute(select(func.count()).select_from(WaitlistContact))
    ).scalar_one()
    return {"count": total}


@router.get("/admin/api/email/contacts")
async def list_waitlist_contacts(
    q: str | None = Query(default=None, max_length=120),
    status: str | None = Query(default=None, max_length=24),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
) -> dict[str, Any]:
    _require_production_admin()
    query = select(WaitlistContact)
    count_query = select(func.count()).select_from(WaitlistContact)
    filters = []
    if q:
        pattern = f"%{q.strip().lower()}%"
        filters.append(
            or_(
                func.lower(WaitlistContact.email).like(pattern),
                func.lower(func.coalesce(WaitlistContact.name, "")).like(pattern),
                func.lower(func.coalesce(WaitlistContact.city, "")).like(pattern),
            )
        )
    if status:
        filters.append(WaitlistContact.email_status == status)
    if filters:
        query = query.where(*filters)
        count_query = count_query.where(*filters)
    contacts = (
        await session.execute(
            query.order_by(WaitlistContact.created_at.desc()).offset(offset).limit(limit)
        )
    ).scalars().all()
    total = (await session.execute(count_query)).scalar_one()
    return {
        "total": total,
        "items": [
            {
                "id": item.id,
                "name": item.name,
                "email": item.email,
                "city": item.city,
                "role": item.role,
                "position": item.position,
                "email_consent": item.email_consent,
                "email_status": item.email_status,
                "created_at": item.created_at,
            }
            for item in contacts
        ],
    }


@router.get("/admin/api/email/campaigns")
async def list_campaigns(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
) -> list[dict[str, Any]]:
    _require_production_admin()
    campaigns = (
        await session.execute(select(EmailCampaign).order_by(EmailCampaign.created_at.desc()))
    ).scalars().all()
    result = []
    for campaign in campaigns:
        status_counts = dict(
            (
                await session.execute(
                    select(EmailCampaignRecipient.status, func.count())
                    .where(EmailCampaignRecipient.campaign_id == campaign.id)
                    .group_by(EmailCampaignRecipient.status)
                )
            ).all()
        )
        result.append(_campaign_json(campaign, status_counts))
    return result


@router.post("/admin/api/email/campaigns")
async def create_campaign(
    payload: CampaignDraftRequest,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
) -> dict[str, Any]:
    _require_production_admin()
    campaign = EmailCampaign(
        name=payload.name.strip(),
        subject=payload.subject.strip(),
        preview_text=payload.preview_text.strip() if payload.preview_text else None,
        headline=payload.headline.strip(),
        body_text=payload.body_text.strip(),
        cta_label=payload.cta_label.strip() if payload.cta_label else None,
        cta_url=payload.cta_url,
        design_json=payload.design_json,
        html_body=payload.html_body,
        plain_text=payload.plain_text,
        status="draft",
        audience_filter={},
        from_name=settings.email_from_name,
        from_address=settings.email_from_address,
        reply_to=settings.email_reply_to,
        recipient_count=0,
    )
    session.add(campaign)
    await session.flush()
    session.add(
        AuditLog(
            actor_user_id=None,
            entity_type="email_campaign",
            entity_id=campaign.id,
            event_name="email_campaign_created",
            description=campaign.name,
            metadata_json={},
        )
    )
    await session.commit()
    return _campaign_json(campaign, {})


@router.put("/admin/api/email/campaigns/{campaign_id}")
async def update_campaign(
    campaign_id: str,
    payload: CampaignDraftRequest,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
) -> dict[str, Any]:
    _require_production_admin()
    campaign = await session.get(EmailCampaign, campaign_id)
    if not campaign or campaign.status != "draft":
        raise HTTPException(status_code=404, detail="Draft campaign not found")
    campaign.name = payload.name.strip()
    campaign.subject = payload.subject.strip()
    campaign.preview_text = payload.preview_text.strip() if payload.preview_text else None
    campaign.headline = payload.headline.strip()
    campaign.body_text = payload.body_text.strip()
    campaign.cta_label = payload.cta_label.strip() if payload.cta_label else None
    campaign.cta_url = payload.cta_url
    campaign.design_json = payload.design_json
    campaign.html_body = payload.html_body
    campaign.plain_text = payload.plain_text
    campaign.test_sent_at = None
    session.add(
        AuditLog(
            actor_user_id=None,
            entity_type="email_campaign",
            entity_id=campaign.id,
            event_name="email_campaign_updated",
            description=campaign.name,
            metadata_json={"visual_builder": bool(payload.design_json)},
        )
    )
    await session.commit()
    return _campaign_json(campaign, {})


@router.post("/admin/api/email/campaigns/{campaign_id}/test")
async def test_campaign(
    campaign_id: str,
    payload: CampaignTestRequest,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
) -> dict[str, str]:
    _require_delivery_enabled()
    campaign = await session.get(EmailCampaign, campaign_id)
    if not campaign or campaign.status != "draft":
        raise HTTPException(status_code=404, detail="Draft campaign not found")
    test_contact = WaitlistContact(
        id=str(uuid4()),
        email=payload.email,
        created_at=datetime.now(UTC),
        email_consent=True,
        email_status="active",
        role="seeker",
        referral_count=0,
        is_bumped=False,
        meta={},
    )
    test_recipient = EmailCampaignRecipient(
        campaign_id=campaign.id,
        contact_id=None,
        email=payload.email,
        name="Yaar Admin",
        status="test",
        attempts=0,
    )
    html_body, text_body, unsubscribe_url = render_campaign_email(
        campaign, test_recipient, test_contact
    )
    await send_resend_email(
        to_email=payload.email,
        subject=f"[TEST] {campaign.subject}",
        html_body=html_body,
        text_body=text_body,
        idempotency_key=f"campaign-test-{campaign.id}-{secrets.token_hex(8)}",
        unsubscribe_url=unsubscribe_url,
    )
    campaign.test_sent_at = datetime.now(UTC)
    await session.commit()
    return {"status": "sent"}


@router.post("/admin/api/email/campaigns/{campaign_id}/launch")
async def launch_campaign(
    campaign_id: str,
    payload: CampaignLaunchRequest,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
) -> dict[str, Any]:
    _require_delivery_enabled()
    if payload.confirmation != "SEND":
        raise HTTPException(status_code=400, detail='Type "SEND" to confirm')
    campaign = (
        await session.execute(
            select(EmailCampaign).where(EmailCampaign.id == campaign_id).with_for_update()
        )
    ).scalar_one_or_none()
    if not campaign or campaign.status != "draft":
        raise HTTPException(status_code=404, detail="Draft campaign not found")
    if not campaign.test_sent_at:
        raise HTTPException(status_code=409, detail="Send a test email before launching")
    contacts_query = select(WaitlistContact).where(
        WaitlistContact.email_consent.is_(True),
        WaitlistContact.email_status == "active",
        WaitlistContact.unsubscribed_at.is_(None),
    )
    contacts_query = contacts_query.where(WaitlistContact.id.in_(payload.contact_ids))
    contacts = (await session.execute(contacts_query)).scalars().all()
    if not contacts:
        raise HTTPException(status_code=409, detail="No eligible recipients")
    if len(contacts) > settings.email_max_campaign_recipients:
        raise HTTPException(status_code=409, detail="Campaign exceeds the recipient limit")
    recipients = [
        EmailCampaignRecipient(
            campaign_id=campaign.id,
            contact_id=contact.id,
            email=contact.email,
            name=contact.name,
            status="queued",
            attempts=0,
        )
        for contact in contacts
    ]
    session.add_all(recipients)
    campaign.status = "sending"
    campaign.recipient_count = len(recipients)
    campaign.launched_at = datetime.now(UTC)
    session.add(
        AuditLog(
            actor_user_id=None,
            entity_type="email_campaign",
            entity_id=campaign.id,
            event_name="email_campaign_launched",
            description=campaign.name,
            metadata_json={"recipient_count": len(recipients)},
        )
    )
    await session.commit()
    failures = await _enqueue_recipients(recipients)
    if failures:
        logger.error(
            "email_campaign_task_enqueue_incomplete",
            campaign_id=campaign.id,
            failures=failures,
        )
    return {"status": "sending", "recipient_count": len(recipients), "enqueue_failures": failures}


@router.post("/admin/api/email/campaigns/{campaign_id}/retry")
async def retry_campaign_queue(
    campaign_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
) -> dict[str, int | str]:
    _require_delivery_enabled()
    campaign = await session.get(EmailCampaign, campaign_id)
    if not campaign or campaign.status not in {"sending", "completed_with_errors"}:
        raise HTTPException(status_code=404, detail="Sendable campaign not found")
    recipients = (
        await session.execute(
            select(EmailCampaignRecipient).where(
                EmailCampaignRecipient.campaign_id == campaign.id,
                EmailCampaignRecipient.status.in_(["queued", "retry"]),
            )
        )
    ).scalars().all()
    failures = await _enqueue_recipients(list(recipients))
    return {"status": "queued", "recipient_count": len(recipients), "enqueue_failures": failures}


@router.post(
    "/api/v1/tasks/email-recipient",
    dependencies=[Depends(verify_gcp_oidc_token)],
)
async def send_campaign_recipient(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    _require_delivery_enabled()
    recipient_id = (await request.json()).get("recipient_id")
    if not recipient_id:
        raise HTTPException(status_code=400, detail="recipient_id is required")
    recipient = (
        await session.execute(
            select(EmailCampaignRecipient)
            .where(EmailCampaignRecipient.id == recipient_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not recipient:
        return {"status": "not_found"}
    if recipient.status not in {"queued", "retry"}:
        return {"status": recipient.status}
    campaign = await session.get(EmailCampaign, recipient.campaign_id)
    contact = await session.get(WaitlistContact, recipient.contact_id)
    if not campaign or not contact:
        recipient.status = "skipped"
        recipient.last_error = "Campaign or contact is missing"
        if campaign:
            await _finalize_campaign_if_done(session, campaign)
        await session.commit()
        return {"status": "skipped"}
    if (
        not contact.email_consent
        or contact.email_status != "active"
        or contact.unsubscribed_at is not None
    ):
        recipient.status = "skipped"
        recipient.last_error = "Contact is suppressed"
        await _finalize_campaign_if_done(session, campaign)
        await session.commit()
        return {"status": "skipped"}
    recipient.attempts += 1
    try:
        html_body, text_body, unsubscribe_url = render_campaign_email(
            campaign, recipient, contact
        )
        recipient.provider_email_id = await send_resend_email(
            to_email=recipient.email,
            subject=campaign.subject,
            html_body=html_body,
            text_body=text_body,
            idempotency_key=f"email-recipient-{recipient.id}",
            unsubscribe_url=unsubscribe_url,
        )
        recipient.status = "sent"
        recipient.sent_at = datetime.now(UTC)
        recipient.last_error = None
        await _finalize_campaign_if_done(session, campaign)
        await session.commit()
        return {"status": "sent"}
    except Exception as exc:
        recipient.status = "failed" if recipient.attempts >= 3 else "retry"
        recipient.last_error = str(exc)[:1000]
        await _finalize_campaign_if_done(session, campaign)
        await session.commit()
        logger.exception("email_recipient_send_failed", recipient_id=recipient.id)
        raise HTTPException(status_code=500, detail="Email delivery failed") from exc


@router.get("/api/v1/email/unsubscribe", response_class=HTMLResponse)
async def unsubscribe_page(token: str) -> HTMLResponse:
    if not verify_unsubscribe_token(token):
        raise HTTPException(status_code=400, detail="Invalid unsubscribe link")
    return HTMLResponse(
        "<!doctype html><html><body style='font-family:Arial;padding:40px'>"
        "<h1>Unsubscribe from Yaar updates?</h1>"
        "<form method='post'><input type='hidden' name='token' value='"
        + token
        + "'><button type='submit'>Unsubscribe</button></form></body></html>"
    )


@router.post("/api/v1/email/unsubscribe")
async def unsubscribe(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> HTMLResponse:
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        token = (await request.json()).get("token")
    else:
        token = (await request.form()).get("token")
    token = token or request.query_params.get("token")
    contact_id = verify_unsubscribe_token(str(token or ""))
    if not contact_id:
        raise HTTPException(status_code=400, detail="Invalid unsubscribe link")
    contact = await session.get(WaitlistContact, contact_id)
    if contact:
        contact.email_status = "unsubscribed"
        contact.email_consent = False
        contact.unsubscribed_at = datetime.now(UTC)
        contact.suppression_reason = "user_unsubscribed"
        await session.commit()
    return HTMLResponse(
        "<!doctype html><html><body style='font-family:Arial;padding:40px'>"
        "<h1>You are unsubscribed</h1><p>Yaar will not send you further email updates.</p>"
        "</body></html>"
    )


@router.post("/api/v1/email/resend-webhook")
async def resend_webhook(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict[str, str]:
    body = await request.body()
    if len(body) > 262_144:
        raise HTTPException(status_code=413, detail="Webhook payload is too large")
    if not verify_resend_webhook(
        body,
        request.headers.get("svix-id"),
        request.headers.get("svix-timestamp"),
        request.headers.get("svix-signature"),
    ):
        raise HTTPException(status_code=403, detail="Invalid webhook signature")
    payload = await request.json()
    event_id = request.headers["svix-id"]
    if (
        await session.execute(
            select(EmailDeliveryEvent.id).where(
                EmailDeliveryEvent.provider_event_id == event_id
            )
        )
    ).scalar_one_or_none():
        return {"status": "duplicate"}
    event_type = str(payload.get("type") or "unknown")
    provider_id = str((payload.get("data") or {}).get("email_id") or "")
    recipient = None
    if provider_id:
        recipient = (
            await session.execute(
                select(EmailCampaignRecipient).where(
                    EmailCampaignRecipient.provider_email_id == provider_id
                )
            )
        ).scalar_one_or_none()
    session.add(
        EmailDeliveryEvent(
            id=str(uuid4()),
            recipient_id=recipient.id if recipient else None,
            provider_event_id=event_id,
            event_type=event_type,
            payload_json=payload,
            created_at=webhook_event_time(payload),
        )
    )
    if recipient:
        if event_type == "email.delivered":
            recipient.status = "delivered"
            recipient.delivered_at = webhook_event_time(payload)
        elif event_type in {"email.bounced", "email.complained"}:
            recipient.status = "bounced" if event_type == "email.bounced" else "complained"
            contact = await session.get(WaitlistContact, recipient.contact_id)
            if contact:
                contact.email_status = "suppressed"
                contact.suppression_reason = event_type
    await session.commit()
    return {"status": "ok"}


def _campaign_json(campaign: EmailCampaign, status_counts: dict[str, int]) -> dict[str, Any]:
    return {
        "id": campaign.id,
        "name": campaign.name,
        "subject": campaign.subject,
        "preview_text": campaign.preview_text,
        "headline": campaign.headline,
        "body_text": campaign.body_text,
        "cta_label": campaign.cta_label,
        "cta_url": campaign.cta_url,
        "design_json": campaign.design_json,
        "html_body": campaign.html_body,
        "plain_text": campaign.plain_text,
        "status": campaign.status,
        "recipient_count": campaign.recipient_count,
        "status_counts": status_counts,
        "test_sent_at": campaign.test_sent_at,
        "launched_at": campaign.launched_at,
        "created_at": campaign.created_at,
    }
