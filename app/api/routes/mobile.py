from datetime import UTC, datetime
from dataclasses import asdict
from hashlib import sha1
import json
import math
import re
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agentic.inquiry_extractor import InquiryExtractionInput
from app.agentic.spec_templates import ProductSpecCatalog, ProductTemplate, build_spec_prompt
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.inquiry_attachment import InquiryAttachment
from app.models.in_app_notification import InAppNotification
from app.models.audit import AuditLog
from app.models.message_log import MessageDirection, MessageLog, MessageProviderStatus
from app.models.quote import Quote
from app.models.outbox import OutboundMessageOutbox
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.support_request import SupportRequest, SupportRequestStatus
from app.models.support_message import SupportMessage, SupportMessageSender
from app.models.user import Buyer, Supplier, User, UserRole
from app.core.config import settings
from app.core.database import get_session
from app.core.phone import normalize_phone
from app.services.mobile_auth import MobileAuthError, decode_access_token
from app.services.inquiry_reorder import create_reorder_draft
from app.services.inquiry_policy import mark_scope_metadata, routing_block_reason
from app.services.inquiry_scope import (
    classify_inquiry_scope,
    looks_like_out_of_scope_request,
    out_of_scope_message,
    validate_spec_value,
)
from app.services.workflow_orchestrator import QUOTEABLE_INQUIRY_STATUSES, OutboundMessage, WorkflowOrchestrator, WorkflowResult
from app.services.workflow_states import project_inquiry_state
from app.services.mobile_push import MobilePushMessage, MobilePushService, dispatch_mobile_pushes, is_expo_push_token
from app.services.mobile_retention import build_buyer_weekly_digest
from app.services.sarvam_ai import (
    SUPPORTED_AUDIO_TYPES,
    SarvamAIService,
    SarvamError,
    normalize_language_code,
)
from app.services.outbox import deliver_pending_outbox, interaction_payload, queue_outbox_message
from app.services.supplier_places import supplier_contact_place
from app.cloud.storage_service import CloudStorageService


router = APIRouter()


class MobileActor(BaseModel):
    user_id: str
    role: Literal["buyer", "supplier", "both"] = "buyer"
    name: str | None = None
    phone: str | None = None
    business_name: str | None = None
    location: str | None = None
    categories: list[str] = Field(default_factory=list)


class VoiceInputMetadata(BaseModel):
    transcript: str = Field(min_length=1, max_length=4000)
    language_code: str = Field(default="unknown", max_length=16)
    language_probability: float | None = Field(default=None, ge=0, le=1)
    request_id: str | None = Field(default=None, max_length=160)
    model: str = Field(default="saaras:v3", max_length=80)
    translated_for_parser: bool = False


class CreateInquiryPayload(BaseModel):
    message: str = Field(min_length=3, max_length=4000)
    location: str | None = Field(default=None, max_length=180)
    gps: dict[str, float | int | str] | None = None
    urgency: str | None = Field(default=None, max_length=80)
    auto_route: bool = False
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)
    voice_input: VoiceInputMetadata | None = None


class TranslateTextPayload(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    source_language_code: str = Field(default="auto", max_length=16)
    target_language_code: str = Field(max_length=16)


class SubmitQuotePayload(BaseModel):
    price: float = Field(gt=0)
    unit: str | None = Field(default=None, max_length=40)
    availability: str | None = Field(default=None, max_length=120)
    delivery_time: str | None = Field(default=None, max_length=160)
    minimum_order_qty: int | None = Field(default=None, ge=1)
    notes: str | None = Field(default=None, max_length=1000)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


class AnswerSpecPayload(BaseModel):
    field: str = Field(min_length=1, max_length=80)
    value: str | int | float | list[str] = Field()

    @field_validator("field")
    @classmethod
    def validate_field(cls, value: str) -> str:
        normalized = value.strip().lower().replace(" ", "_")
        if not normalized.replace("_", "").isalnum():
            raise ValueError("Specification field must contain letters, numbers, or underscores")
        return normalized


class UpdateSpecsPayload(BaseModel):
    specs: dict[str, str | int | float | bool | list[str] | None] = Field(min_length=1, max_length=40)


class UpdateMobileProfilePayload(BaseModel):
    name: str | None = Field(default=None, max_length=160)
    mobile: str | None = Field(default=None, max_length=24)
    business_name: str | None = Field(default=None, max_length=180)
    business_address: str | None = Field(default=None, max_length=180)
    service_radius_km: int | None = Field(default=None, ge=1, le=500)
    catalog: list[str] | None = Field(default=None, max_length=100)
    expo_push_token: str | None = Field(default=None, max_length=512)
    bio: str | None = Field(default=None, max_length=1000)
    upi_id: str | None = Field(default=None, max_length=160)
    gender: str | None = Field(default=None, max_length=40)
    available_for: list[str] | None = Field(default=None, max_length=100)
    accepting_leads: bool | None = None
    notification_frequency: Literal["essential", "balanced", "more"] | None = None
    quiet_hours_enabled: bool | None = None
    quiet_hours_start: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    quiet_hours_end: str | None = Field(default=None, pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    notification_timezone: str | None = Field(default=None, max_length=64)
    weekly_digest_enabled: bool | None = None
    retention_push_enabled: bool | None = None
    urgent_leads_during_quiet_hours: bool | None = None
    preferred_language: Literal["en-IN", "hi-IN", "gu-IN"] | None = None


class ReorderInquiryPayload(BaseModel):
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)
    location: str = Field(min_length=2, max_length=180)
    gps: dict[str, float | int | str]


class SupportRequestPayload(BaseModel):
    channel: Literal["app"] = "app"
    message: str = Field(min_length=10, max_length=1000)
    category: Literal["general", "account_deletion"] = "general"


class SupportReplyPayload(BaseModel):
    message: str = Field(min_length=2, max_length=4000)


class MobileEventPayload(BaseModel):
    name: str = Field(min_length=2, max_length=80, pattern=r"^[a-z][a-z0-9_]+$")
    properties: dict[str, str | int | float | bool | None] = Field(default_factory=dict, max_length=20)


def _inquiry_code(inquiry: Inquiry) -> str:
    return (inquiry.metadata_json or {}).get("short_code") or f"YQ-{inquiry.id[:6].upper()}"


def _safe_attachment_name(value: str | None) -> str:
    normalized = re.sub(r"[^A-Za-z0-9._-]+", "-", value or "product-photo").strip(".-")
    return normalized[:120] or "product-photo"


def _matches_image_signature(content_type: str, data: bytes) -> bool:
    if content_type == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if content_type == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/webp":
        return len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP"
    return False


def _supplier_delivery_area(value: str | None) -> str | None:
    if not value:
        return None
    if re.search(r"-?\d{1,2}(?:\.\d+)?\s*,\s*-?\d{1,3}(?:\.\d+)?", value):
        return "Delivery area available after buyer confirmation"
    parts = [part.strip() for part in value.split(",") if part.strip()]
    return ", ".join(parts[-3:]) if len(parts) > 3 else value.strip()


def _attachment_dict(attachment: InquiryAttachment) -> dict:
    return {
        "id": attachment.id,
        "inquiry_id": attachment.inquiry_id,
        "filename": attachment.filename,
        "content_type": attachment.content_type,
        "size_bytes": attachment.size_bytes,
        "content_path": f"/api/v1/mobile/attachments/{attachment.id}/content",
        "created_at": attachment.created_at.isoformat() if attachment.created_at else None,
    }


async def _inquiry_attachments(session: AsyncSession, inquiry_id: str) -> list[dict]:
    attachments = (
        await session.execute(
            select(InquiryAttachment)
            .where(InquiryAttachment.inquiry_id == inquiry_id)
            .order_by(InquiryAttachment.created_at.asc())
        )
    ).scalars().all()
    return [_attachment_dict(item) for item in attachments]


def _verify_mobile_jwt(authorization: str | None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    try:
        return decode_access_token(token)
    except MobileAuthError as error:
        raise HTTPException(status_code=401, detail=str(error))


async def _actor_from_headers(
    authorization: str | None = Header(None),
    x_yaar_user_id: str | None = Header(None),
    x_yaar_role: str = Header("buyer"),
    x_yaar_name: str | None = Header(None),
    x_yaar_phone: str | None = Header(None),
    x_yaar_business_name: str | None = Header(None),
    x_yaar_location: str | None = Header(None),
    x_yaar_categories: str | None = Header(None),
) -> MobileActor:
    claims = _verify_mobile_jwt(authorization)
    token_user_id = claims.get("sub")
    if token_user_id and x_yaar_user_id and token_user_id != x_yaar_user_id:
        raise HTTPException(status_code=403, detail="Header user does not match bearer token")
    resolved_user_id = token_user_id
    token_role = claims.get("role")
    role = token_role if token_role in {"buyer", "supplier", "both"} else "buyer"
    categories = [part.strip() for part in (x_yaar_categories or "").split(",") if part.strip()]
    return MobileActor(
        user_id=resolved_user_id,
        role=role,
        name=x_yaar_name or claims.get("name"),
        phone=claims.get("phone") or x_yaar_phone,
        business_name=x_yaar_business_name,
        location=x_yaar_location,
        categories=categories,
    )


async def _get_or_create_mobile_user(session: AsyncSession, actor: MobileActor) -> User:
    user = await session.get(User, actor.user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=401, detail="Mobile account is unavailable")
    if actor.phone and user.phone != normalize_phone(actor.phone, settings.default_country_code):
        raise HTTPException(status_code=403, detail="Token phone does not match account")
    return user


async def _queue_workflow_outbound(
    session: AsyncSession,
    workflow: WorkflowResult | None,
    source_id: str,
) -> None:
    if not workflow:
        return
    existing = (
        await session.execute(
            select(OutboundMessageOutbox.id)
            .where(OutboundMessageOutbox.source_message_id == source_id)
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing:
        return
    for index, outbound in enumerate(workflow.extra_outbound_messages or []):
        if outbound.location_request:
            kind = "location_request"
            payload = {}
        elif outbound.interaction:
            payload = interaction_payload(outbound.interaction)
            kind = "interactive_cta_url" if payload["cta_url"] else (
                "interactive_list" if payload["rows"] else "interactive_buttons"
            )
        else:
            kind = "text"
            payload = {}
        queue_outbox_message(
            session,
            source_message_id=source_id,
            index=index,
            to_phone=outbound.to_phone,
            kind=kind,
            body=outbound.body,
            payload=payload,
        )


async def _deliver_mobile_workflow(
    session: AsyncSession,
    source_id: str,
    push_messages: list[MobilePushMessage] | None,
) -> None:
    await dispatch_mobile_pushes(session, push_messages)
    await deliver_pending_outbox(session, source_id)


async def _ensure_buyer(session: AsyncSession, user: User, actor: MobileActor) -> Buyer:
    result = await session.execute(select(Buyer).where(Buyer.user_id == user.id))
    buyer = result.scalar_one_or_none()
    if buyer is None:
        buyer = Buyer(
            user_id=user.id,
            business_name=actor.business_name,
            location=actor.location,
            metadata_json={"mobile_user_id": actor.user_id, "source": "mobile_app"},
        )
        session.add(buyer)
        await session.flush()
    else:
        buyer.business_name = actor.business_name or buyer.business_name
        buyer.location = actor.location or buyer.location
        buyer.metadata_json = {**(buyer.metadata_json or {}), "mobile_user_id": actor.user_id}
    return buyer


async def _ensure_supplier(session: AsyncSession, user: User, actor: MobileActor) -> Supplier:
    result = await session.execute(select(Supplier).where(Supplier.user_id == user.id))
    supplier = result.scalar_one_or_none()
    if supplier is None:
        raise HTTPException(status_code=403, detail="Supplier access must be created by a Yaar admin")
    if not supplier.is_active or (supplier.metadata_json or {}).get("verification_status") != "approved":
        raise HTTPException(status_code=403, detail="Supplier access is not active")
    supplier.metadata_json = {**(supplier.metadata_json or {}), "mobile_user_id": actor.user_id}
    return supplier


def _quote_dict(quote: Quote, supplier: Supplier | None = None) -> dict:
    return {
        "id": quote.id,
        "inquiry_id": quote.inquiry_id,
        "supplier_id": quote.supplier_id,
        "price": float(quote.price) if quote.price is not None else None,
        "currency": quote.currency,
        "unit": quote.unit,
        "availability": quote.availability,
        "delivery_time": quote.delivery_time,
        "minimum_order_qty": quote.minimum_order_qty,
        "notes": quote.notes,
        "structured_json": quote.structured_json or {},
        "created_at": quote.created_at.isoformat() if quote.created_at else None,
        "updated_at": quote.updated_at.isoformat() if quote.updated_at else None,
        "supplier": {
            "id": supplier.id,
            "business_name": supplier.shop_name,
            "location": supplier.location,
            "response_score": supplier.response_score,
        } if supplier else None,
    }


def _shared_contact_dict(
    role: Literal["buyer", "supplier"],
    user: User | None,
    business_name: str | None = None,
    maps_url: str | None = None,
    address: str | None = None,
) -> dict | None:
    if not user or not user.phone_e164:
        return None
    contact = {
        "role": role,
        "name": user.display_name or None,
        "business_name": business_name,
        "phone": user.phone_e164,
    }
    if maps_url:
        contact["maps_url"] = maps_url
    if address:
        contact["address"] = address
    return contact


def _spec_prompt_dict(plan, fallback_fields: list[str] | None = None) -> dict | None:
    prompt = build_spec_prompt(plan)
    if prompt:
        return prompt

    remaining = list(fallback_fields or [])
    if not remaining:
        return None
    field = remaining[0]
    return {
        "field": field,
        "label": field.replace("_", " ").title(),
        "question": f"What {field.replace('_', ' ')} do you need?",
        "options": [],
        "input_type": "text",
        "allow_custom": True,
        "progress": {"current": 1, "total": len(remaining), "remaining": len(remaining)},
    }


def _inquiry_dict(
    inquiry: Inquiry,
    quote_count: int = 0,
    route_status: str | None = None,
    route_id: str | None = None,
    audience: Literal["buyer", "supplier"] = "buyer",
    supplier_id: str | None = None,
) -> dict:
    structured = dict(inquiry.structured_json or {})
    metadata = dict(inquiry.metadata_json or {})
    if audience == "supplier":
        for key in ("location", "address", "delivery_address", "gps", "phone", "mobile"):
            structured.pop(key, None)
        public_metadata = {
            key: metadata.get(key)
            for key in (
                "short_code",
                "product_category",
                "product_key",
                "product_name",
                "source_channel",
            )
            if metadata.get(key) is not None
        }
        product_label = (
            metadata.get("product_name")
            or metadata.get("product_key")
            or structured.get("product")
            or structured.get("item")
            or "Industrial hardware request"
        )
        raw_message = str(product_label)
        location = _supplier_delivery_area(inquiry.location)
    else:
        public_metadata = {
            key: value
            for key, value in metadata.items()
            if key not in {"raw_intake_plan", "mobile_user_id", "gps"}
        }
        raw_message = inquiry.raw_message
        location = inquiry.location
    confirmed_supplier_id = metadata.get("confirmed_supplier_id")
    supplier_outcome = "pending"
    if audience == "supplier":
        if confirmed_supplier_id:
            supplier_outcome = "won" if confirmed_supplier_id == supplier_id else "lost"
        elif inquiry.status in {
            InquiryStatus.closed,
            InquiryStatus.cancelled,
            InquiryStatus.expired,
        }:
            supplier_outcome = "lost"
    can_quote = (
        audience == "supplier"
        and inquiry.status in QUOTEABLE_INQUIRY_STATUSES
        and str(route_status) not in {
            str(InquirySupplierRouteStatus.declined),
            str(InquirySupplierRouteStatus.expired),
            "declined",
            "expired",
        }
    )
    projection = project_inquiry_state(
        inquiry.status,
        audience=audience,
        routing_outcome=metadata.get("routing_outcome"),
        route_status=route_status,
        supplier_id=supplier_id,
        confirmed_supplier_id=confirmed_supplier_id or metadata.get("selected_supplier_id"),
    )
    return {
        "id": inquiry.id,
        "code": _inquiry_code(inquiry),
        **({"buyer_id": inquiry.buyer_id} if audience == "buyer" else {}),
        "raw_message": raw_message,
        "structured_json": structured,
        "status": str(inquiry.status),
        "workflow_state": projection.state,
        "workflow_label": projection.label,
        "next_action": projection.next_action,
        "workflow_tone": projection.tone.value,
        "is_terminal": projection.terminal,
        "missing_fields": inquiry.missing_fields or [],
        "next_question": metadata.get("spec_prompt") if audience == "buyer" else None,
        "location": location,
        "delivery_area": location if audience == "supplier" else inquiry.location,
        "urgency": inquiry.urgency,
        "expires_at": inquiry.expires_at.isoformat() if inquiry.expires_at else None,
        "metadata_json": public_metadata,
        "quote_count": quote_count,
        "route_id": route_id,
        "route_status": route_status,
        "source_channel": (inquiry.metadata_json or {}).get("source_channel", "app"),
        "supplier_outcome": supplier_outcome if audience == "supplier" else None,
        "can_quote": can_quote if audience == "supplier" else None,
        "created_at": inquiry.created_at.isoformat() if inquiry.created_at else None,
        "updated_at": inquiry.updated_at.isoformat() if inquiry.updated_at else None,
    }


async def _owned_buyer_inquiry(
    session: AsyncSession,
    actor: MobileActor,
    inquiry_id: str,
) -> tuple[User, Buyer, Inquiry]:
    _require_mobile_role(actor, "buyer")
    user = await _get_or_create_mobile_user(session, actor)
    buyer = await _ensure_buyer(session, user, actor)
    inquiry = await session.get(Inquiry, inquiry_id)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    if inquiry.buyer_id != buyer.id:
        raise HTTPException(status_code=403, detail="Not authorized for this inquiry")
    return user, buyer, inquiry


async def _refresh_spec_plan(
    session: AsyncSession,
    orchestrator: WorkflowOrchestrator,
    inquiry: Inquiry,
) -> None:
    metadata = dict(inquiry.metadata_json or {})
    catalog = await orchestrator.inquiry_extractor._get_catalog(session)
    product_key = metadata.get("product_key")
    template = ProductTemplate.from_snapshot(metadata.get("spec_schema_snapshot"))
    if template is None:
        template = catalog.first_template(product_key) if product_key else None
    if template is None:
        template = catalog.identify(
            inquiry.raw_message,
            product_key or metadata.get("product_name"),
        )
    if template is None and product_key:
        from app.agentic.research_agent import HardwareResearchAgent

        template = await HardwareResearchAgent().get_specification(
            session,
            product_key,
            category_key=metadata.get("product_category"),
        )

    if template:
        plan = catalog.plan_missing_specs(template, inquiry.structured_json or {})
        inquiry.missing_fields = list(plan.missing_fields)
        if not (inquiry.structured_json or {}).get("location") and not inquiry.location:
            inquiry.missing_fields.append("location")
        metadata["spec_prompt"] = (
            {
                "field": "location",
                "label": "Delivery area",
                "question": "Which city or area should suppliers serve for this request?",
                "options": [],
                "input_type": "text",
                "allow_custom": True,
                "progress": {"current": 1, "total": 1, "remaining": 1},
            }
            if inquiry.missing_fields == ["location"]
            else _spec_prompt_dict(plan, inquiry.missing_fields)
        )
    else:
        remaining = [
            field
            for field in (inquiry.missing_fields or [])
            if not (inquiry.structured_json or {}).get(field)
        ]
        inquiry.missing_fields = remaining
        metadata["spec_prompt"] = _spec_prompt_dict(None, remaining)
    inquiry.metadata_json = metadata
    inquiry.status = InquiryStatus.missing_specs if inquiry.missing_fields else InquiryStatus.ready_to_route


def _profile_dict(
    user: User,
    buyer: Buyer | None,
    supplier: Supplier | None,
) -> dict:
    metadata = dict((supplier or buyer).metadata_json or {}) if (supplier or buyer) else {}
    return {
        "id": user.id,
        "buyer_id": buyer.id if buyer else None,
        "supplier_id": supplier.id if supplier else None,
        "name": user.display_name or "",
        "mobile": user.phone_e164,
        "preferred_language": normalize_language_code(user.preferred_language, allow_auto=False),
        "account_type": "business" if supplier else "personal",
        "business_name": supplier.shop_name if supplier else buyer.business_name if buyer else None,
        "business_address": supplier.location if supplier else buyer.location if buyer else None,
        "service_radius_km": metadata.get("service_radius_km", 50),
        "catalog": supplier.categories or supplier.products or [] if supplier else [],
        "reputation": supplier.response_score if supplier else 0,
        "is_verified_shop": (
            (supplier.metadata_json or {}).get("verification_status") == "approved"
            if supplier
            else False
        ),
        "expo_push_token": metadata.get("expo_push_token"),
        "bio": metadata.get("bio"),
        "upi_id": metadata.get("upi_id"),
        "gender": metadata.get("gender"),
        "available_for": metadata.get("available_for", []),
        "accepting_leads": metadata.get("accepting_leads", True) if supplier else None,
        "notification_frequency": metadata.get("notification_frequency", "balanced"),
        "quiet_hours_enabled": metadata.get("quiet_hours_enabled", True),
        "quiet_hours_start": metadata.get("quiet_hours_start", "21:00"),
        "quiet_hours_end": metadata.get("quiet_hours_end", "08:00"),
        "notification_timezone": metadata.get("notification_timezone", "Asia/Kolkata"),
        "weekly_digest_enabled": metadata.get("weekly_digest_enabled", True) if buyer else False,
        "retention_push_enabled": metadata.get("retention_push_enabled", True) if buyer else False,
        "urgent_leads_during_quiet_hours": metadata.get("urgent_leads_during_quiet_hours", False),
    }


def _clean_gps(value: dict[str, float | int | str] | None) -> dict[str, float] | None:
    if not value:
        return None
    try:
        latitude = float(value["latitude"])
        longitude = float(value["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if not math.isfinite(latitude) or not math.isfinite(longitude):
        return None
    if abs(latitude) > 90 or abs(longitude) > 180:
        return None
    gps: dict[str, float] = {"latitude": latitude, "longitude": longitude}
    try:
        accuracy = float(value.get("accuracy"))  # type: ignore[arg-type]
        if accuracy >= 0:
            gps["accuracy"] = accuracy
    except (TypeError, ValueError):
        pass
    return gps


def _remove_resolved_location_fields(fields: list[str], gps: dict[str, float] | None) -> list[str]:
    if not gps:
        return fields
    location_fields = {"location", "delivery_location", "delivery_area", "current_location"}
    return [field for field in fields if field.strip().lower() not in location_fields]


@router.get("/me")
async def get_mobile_profile(
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    buyer = await _ensure_buyer(session, user, actor) if actor.role in {"buyer", "both"} else None
    supplier = await _ensure_supplier(session, user, actor) if actor.role in {"supplier", "both"} else None
    await session.commit()
    return {
        "profile": _profile_dict(
            user,
            buyer,
            supplier,
        )
    }


def _notification_dict(notification: InAppNotification) -> dict:
    return {
        "id": notification.id,
        "title": notification.title,
        "body": notification.body,
        "category": notification.category,
        "priority": notification.priority,
        "data": notification.data_json or {},
        "read_at": notification.read_at.isoformat() if notification.read_at else None,
        "created_at": notification.created_at.isoformat() if notification.created_at else None,
    }


@router.patch("/me")
async def update_mobile_profile(
    payload: UpdateMobileProfilePayload,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    buyer = await _ensure_buyer(session, user, actor) if actor.role in {"buyer", "both"} else None
    supplier = await _ensure_supplier(session, user, actor) if actor.role in {"supplier", "both"} else None
    updates = payload.model_dump(exclude_unset=True)
    if "expo_push_token" in updates and updates["expo_push_token"] is not None:
        if not is_expo_push_token(updates["expo_push_token"]):
            raise HTTPException(status_code=422, detail="This device returned an invalid Expo notification token")
    if supplier:
        admin_managed_fields = {
            "name",
            "business_name",
            "business_address",
            "service_radius_km",
            "catalog",
            "bio",
            "upi_id",
            "gender",
            "available_for",
        }
        attempted = sorted(admin_managed_fields.intersection(updates))
        if attempted:
            raise HTTPException(
                status_code=403,
                detail="Supplier profile and catalog are managed by the Yaar admin team",
            )
    if updates.get("name"):
        user.display_name = updates["name"].strip()
    if updates.get("preferred_language"):
        user.preferred_language = normalize_language_code(
            updates["preferred_language"], allow_auto=False
        )

    profile = supplier or buyer
    if supplier:
        if updates.get("business_name"):
            supplier.shop_name = updates["business_name"].strip()
        if updates.get("business_address"):
            supplier.location = updates["business_address"].strip()
        if "catalog" in updates:
            supplier.categories = [item.strip() for item in updates["catalog"] if item.strip()]
    elif buyer:
        if updates.get("business_name"):
            buyer.business_name = updates["business_name"].strip()
        if updates.get("business_address"):
            buyer.location = updates["business_address"].strip()

    if profile:
        metadata = dict(profile.metadata_json or {})
        for key in {
            "service_radius_km",
            "expo_push_token",
            "bio",
            "upi_id",
            "gender",
            "available_for",
            "accepting_leads",
            "notification_frequency",
            "quiet_hours_enabled",
            "quiet_hours_start",
            "quiet_hours_end",
            "notification_timezone",
            "weekly_digest_enabled",
            "retention_push_enabled",
            "urgent_leads_during_quiet_hours",
        }:
            if key in updates:
                metadata[key] = updates[key]
        if "expo_push_token" in updates:
            metadata["expo_push_token_updated_at"] = datetime.now(UTC).isoformat()
        profile.metadata_json = metadata

    await session.commit()
    return {
        "profile": _profile_dict(
            user,
            buyer,
            supplier,
        )
    }


@router.post("/language/translate")
async def translate_mobile_text(
    payload: TranslateTextPayload,
    actor: MobileActor = Depends(_actor_from_headers),
) -> dict:
    _ = actor
    try:
        result = await SarvamAIService().translate_text(
            payload.text,
            source_language_code=payload.source_language_code,
            target_language_code=payload.target_language_code,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except SarvamError as error:
        raise HTTPException(
            status_code=503,
            detail="Language translation is temporarily unavailable",
        ) from error
    return {"translation": asdict(result)}


@router.post("/inquiries/transcribe-audio")
async def transcribe_mobile_inquiry_audio(
    file: UploadFile = File(...),
    language_code: str = "unknown",
    actor: MobileActor = Depends(_actor_from_headers),
) -> dict:
    _require_mobile_role(actor, "buyer")
    content_type = (file.content_type or "").split(";", 1)[0].strip().lower()
    if content_type not in SUPPORTED_AUDIO_TYPES:
        raise HTTPException(status_code=415, detail="Use an MP3, M4A, WAV, OGG, or WebM voice note")
    data = await file.read(settings.sarvam_max_audio_bytes + 1)
    if not data:
        raise HTTPException(status_code=422, detail="The selected voice note is empty")
    if len(data) > settings.sarvam_max_audio_bytes:
        raise HTTPException(status_code=413, detail="Voice notes must be 10 MB or smaller")
    filename = _safe_attachment_name(file.filename or "voice-note.ogg")
    try:
        result = await SarvamAIService().transcribe_audio(
            data,
            filename=filename,
            content_type=content_type,
            language_code=language_code,
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except SarvamError as error:
        if error.is_unreadable_audio:
            raise HTTPException(
                status_code=422,
                detail="This recording could not be read. Record clearly for at least 2 seconds and try again.",
            ) from error
        raise HTTPException(
            status_code=503,
            detail="Voice transcription is temporarily unavailable. You can type the request instead.",
        ) from error
    return {"transcription": asdict(result)}


@router.post("/me/push/test")
async def test_mobile_push_notification(
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    try:
        result = await MobilePushService().send_to_phone(
            session,
            MobilePushMessage(
                to_phone=user.phone,
                title="Yaar notifications are ready",
                body="You will receive sourcing updates on this device.",
                data={"event": "push_test", "persona": actor.role},
                priority="normal",
                bypass_quiet_hours=True,
            ),
        )
    except Exception as exc:
        logger.exception("mobile_push_test_failed", user_id=user.id)
        raise HTTPException(status_code=502, detail="Expo could not send the test notification. Check push credentials and try again.") from exc
    await session.commit()
    if not result or result.get("status") == "in_app_only":
        raise HTTPException(status_code=409, detail="No valid notification token is registered for this device")
    if result.get("status") == "error":
        error_code = (result.get("details") or {}).get("error") or "Expo delivery error"
        raise HTTPException(status_code=502, detail=f"Notification test failed: {error_code}")
    return {"status": "sent", "ticket_id": result.get("id")}


@router.get("/notifications")
async def list_mobile_notifications(
    limit: int = 50,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    safe_limit = min(max(limit, 1), 100)
    notifications = (
        await session.execute(
            select(InAppNotification)
            .where(InAppNotification.user_id == user.id)
            .order_by(InAppNotification.created_at.desc())
            .limit(safe_limit)
        )
    ).scalars().all()
    unread_count = (
        await session.execute(
            select(func.count(InAppNotification.id)).where(
                InAppNotification.user_id == user.id,
                InAppNotification.read_at.is_(None),
            )
        )
    ).scalar_one()
    return {
        "notifications": [_notification_dict(item) for item in notifications],
        "unread_count": int(unread_count or 0),
    }


@router.patch("/notifications/{notification_id}/read")
async def mark_mobile_notification_read(
    notification_id: str,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    notification = await session.get(InAppNotification, notification_id)
    if not notification or notification.user_id != user.id:
        raise HTTPException(status_code=404, detail="Notification not found")
    if notification.read_at is None:
        notification.read_at = datetime.now(UTC)
        await session.commit()
    return {"notification": _notification_dict(notification)}


@router.post("/notifications/read-all")
async def mark_all_mobile_notifications_read(
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    notifications = (
        await session.execute(
            select(InAppNotification).where(
                InAppNotification.user_id == user.id,
                InAppNotification.read_at.is_(None),
            )
        )
    ).scalars().all()
    read_at = datetime.now(UTC)
    for notification in notifications:
        notification.read_at = read_at
    await session.commit()
    return {"updated": len(notifications)}


@router.post("/support-requests", status_code=201)
async def create_mobile_support_request(
    payload: SupportRequestPayload,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    message = payload.message.strip()
    if len(message) < 10:
        raise HTTPException(status_code=422, detail="Please describe what you need help with.")
    user = await _get_or_create_mobile_user(session, actor)
    request = SupportRequest(
        user_id=user.id,
        phone=user.phone_e164,
        role=actor.role,
        category=payload.category,
        channel="app",
        message=message,
        status=SupportRequestStatus.open,
        metadata_json={"source": "mobile_app"},
    )
    session.add(request)
    await session.flush()
    session.add(
        SupportMessage(
            support_request_id=request.id,
            sender=SupportMessageSender.user,
            message=message,
        )
    )
    await session.commit()
    return {
        "request_id": request.id,
        "message": "Your request is with the Yaar team. We will contact you shortly.",
        "contact_email": "krishn@yaar.buzz",
    }


@router.get("/support-requests")
async def get_mobile_support_requests(
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    requests = (
        await session.execute(
            select(SupportRequest)
            .where(SupportRequest.user_id == user.id)
            .order_by(SupportRequest.created_at.desc())
            .limit(50)
        )
    ).scalars().all()
    request_ids = [item.id for item in requests]
    messages = (
        await session.execute(
            select(SupportMessage)
            .where(SupportMessage.support_request_id.in_(request_ids))
            .order_by(SupportMessage.created_at.asc())
        )
    ).scalars().all() if request_ids else []
    messages_by_request: dict[str, list[dict]] = {}
    for message in messages:
        messages_by_request.setdefault(message.support_request_id, []).append(
            {
                "id": message.id,
                "sender": str(message.sender),
                "message": message.message,
                "created_at": message.created_at.isoformat() if message.created_at else None,
            }
        )
    return {
        "requests": [
            {
                "id": item.id,
                "category": item.category,
                "channel": item.channel,
                "message": item.message,
                "status": str(item.status),
                "admin_response": item.admin_response,
                "responded_at": item.responded_at.isoformat() if item.responded_at else None,
                "created_at": item.created_at.isoformat() if item.created_at else None,
                "messages": messages_by_request.get(item.id, []),
            }
            for item in requests
        ]
    }


@router.post("/events", status_code=202)
async def capture_mobile_event(
    payload: MobileEventPayload,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    session.add(
        AuditLog(
            actor_user_id=user.id,
            entity_type="mobile_session",
            entity_id=user.id,
            event_name=f"mobile_{payload.name}",
            description="Mobile product event",
            metadata_json={"role": actor.role, **payload.properties},
        )
    )
    await session.commit()
    return {"accepted": True}


@router.post("/support-requests/{request_id}/reply", status_code=201)
async def reply_to_mobile_support_request(
    request_id: str,
    payload: SupportReplyPayload,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    support_request = (
        await session.execute(
            select(SupportRequest)
            .where(SupportRequest.id == request_id, SupportRequest.user_id == user.id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not support_request:
        raise HTTPException(status_code=404, detail="Support request not found")
    message = payload.message.strip()
    session.add(
        SupportMessage(
            support_request_id=support_request.id,
            sender=SupportMessageSender.user,
            message=message,
        )
    )
    support_request.status = SupportRequestStatus.in_progress
    support_request.resolved_at = None
    await session.commit()
    return {"status": str(support_request.status), "request_id": support_request.id}


@router.post("/account/deletion-request", status_code=202)
async def request_mobile_account_deletion(
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    existing = (
        await session.execute(
            select(SupportRequest).where(
                SupportRequest.user_id == user.id,
                SupportRequest.category == "account_deletion",
                SupportRequest.status.in_([
                    SupportRequestStatus.open,
                    SupportRequestStatus.in_progress,
                    SupportRequestStatus.waiting_for_user,
                ]),
            )
        )
    ).scalar_one_or_none()
    if not existing:
        existing = SupportRequest(
            user_id=user.id,
            phone=user.phone_e164,
            role=actor.role,
            category="account_deletion",
            channel="app",
            message="Delete my Yaar account and associated personal data.",
            status=SupportRequestStatus.open,
            metadata_json={"source": "mobile_app", "identity_verified_by": "whatsapp_otp"},
        )
        session.add(existing)
        await session.flush()
    await session.commit()
    return {
        "request_id": existing.id,
        "status": str(existing.status),
        "message": "Your verified account-deletion request has been submitted.",
    }


def _require_mobile_role(actor: MobileActor, role: Literal["buyer", "supplier"]) -> None:
    if actor.role != role:
        raise HTTPException(status_code=403, detail=f"This endpoint requires a {role} account")


def _quote_count_subquery():
    return (
        select(Quote.inquiry_id, func.count(Quote.id).label("quote_count"))
        .where(Quote.is_current.is_(True))
        .group_by(Quote.inquiry_id)
        .subquery()
    )


@router.get("/buyer/requests")
async def mobile_buyer_requests(
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_mobile_role(actor, "buyer")
    user = await _get_or_create_mobile_user(session, actor)
    buyer = await _ensure_buyer(session, user, actor)
    quote_counts = _quote_count_subquery()
    rows = (
        await session.execute(
            select(Inquiry, func.coalesce(quote_counts.c.quote_count, 0))
            .outerjoin(quote_counts, quote_counts.c.inquiry_id == Inquiry.id)
            .where(Inquiry.buyer_id == buyer.id)
            .order_by(Inquiry.created_at.desc())
        )
    ).all()
    await session.commit()
    return {"requests": [_inquiry_dict(inquiry, int(count or 0)) for inquiry, count in rows]}


@router.get("/buyer/requests/{inquiry_id}")
async def mobile_buyer_request_detail(
    inquiry_id: str,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_mobile_role(actor, "buyer")
    _user, _buyer, inquiry = await _owned_buyer_inquiry(session, actor, inquiry_id)
    quote_rows = (
        await session.execute(
            select(Quote, Supplier)
            .join(Supplier, Supplier.id == Quote.supplier_id)
            .where(Quote.inquiry_id == inquiry.id, Quote.is_current.is_(True))
            .order_by(Quote.price.asc().nulls_last(), Quote.created_at.asc())
        )
    ).all()
    metadata = dict(inquiry.metadata_json or {})
    confirmed_supplier_id = metadata.get("confirmed_supplier_id") or metadata.get("selected_supplier_id")
    confirmed_supplier = next(
        (supplier for _quote, supplier in quote_rows if supplier.id == confirmed_supplier_id),
        None,
    )
    confirmed_supplier_user = (
        await session.get(User, confirmed_supplier.user_id)
        if inquiry.status == InquiryStatus.supplier_selected and confirmed_supplier
        else None
    )
    confirmed_place = supplier_contact_place(confirmed_supplier) if confirmed_supplier else None
    shared_contact = _shared_contact_dict(
        "supplier",
        confirmed_supplier_user,
        confirmed_supplier.shop_name if confirmed_supplier else None,
        confirmed_place.get("maps_url") if confirmed_place else None,
        confirmed_place.get("formatted_address") if confirmed_place else None,
    )
    await session.commit()
    return {
        "request": {
            **_inquiry_dict(inquiry, len(quote_rows)),
            "attachments": await _inquiry_attachments(session, inquiry.id),
            "shared_contact": shared_contact,
        },
        "quotes": [_quote_dict(quote, supplier) for quote, supplier in quote_rows],
    }


@router.post("/inquiries/{inquiry_id}/attachments", status_code=201)
async def upload_mobile_inquiry_attachment(
    inquiry_id: str,
    file: UploadFile = File(...),
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_mobile_role(actor, "buyer")
    user, _buyer, inquiry = await _owned_buyer_inquiry(session, actor, inquiry_id)
    if inquiry.status not in {
        InquiryStatus.draft_inquiry,
        InquiryStatus.missing_specs,
        InquiryStatus.ready_to_route,
        InquiryStatus.human_review,
    }:
        raise HTTPException(status_code=409, detail="Photos cannot be changed after supplier routing")
    content_type = (file.content_type or "").lower()
    if content_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(status_code=415, detail="Use a JPEG, PNG, or WebP product photo")
    existing_count = await session.scalar(
        select(func.count(InquiryAttachment.id)).where(InquiryAttachment.inquiry_id == inquiry.id)
    )
    if int(existing_count or 0) >= 4:
        raise HTTPException(status_code=409, detail="A request can include up to four product photos")
    data = await file.read(8 * 1024 * 1024 + 1)
    if not data:
        raise HTTPException(status_code=422, detail="The selected photo is empty")
    if len(data) > 8 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Product photos must be 8 MB or smaller")
    if not _matches_image_signature(content_type, data):
        raise HTTPException(status_code=415, detail="The selected file is not a valid product photo")
    filename = _safe_attachment_name(file.filename)
    object_name = f"inquiries/{inquiry.id}/{uuid4()}-{filename}"
    storage = CloudStorageService()
    object_uri = await run_in_threadpool(
        storage.upload_bytes,
        object_name,
        data,
        content_type,
    )
    if not object_uri:
        raise HTTPException(status_code=503, detail="Product photo storage is unavailable")
    attachment = InquiryAttachment(
        inquiry_id=inquiry.id,
        uploaded_by_user_id=user.id,
        filename=filename,
        object_uri=object_uri,
        content_type=content_type,
        size_bytes=len(data),
        metadata_json={"source": "mobile_app"},
    )
    session.add(attachment)
    metadata = dict(inquiry.metadata_json or {})
    metadata["attachment_count"] = int(existing_count or 0) + 1
    inquiry.metadata_json = metadata
    try:
        await session.flush()
        await session.commit()
    except Exception:
        await session.rollback()
        await run_in_threadpool(storage.delete, object_uri)
        raise
    return {"attachment": _attachment_dict(attachment)}


@router.get("/attachments/{attachment_id}/content")
async def get_mobile_attachment_content(
    attachment_id: str,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> Response:
    user = await _get_or_create_mobile_user(session, actor)
    attachment = await session.get(InquiryAttachment, attachment_id)
    if not attachment:
        raise HTTPException(status_code=404, detail="Attachment not found")
    inquiry = await session.get(Inquiry, attachment.inquiry_id)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    allowed = False
    if actor.role == "buyer":
        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
        allowed = bool(buyer and inquiry.buyer_id == buyer.id)
    elif actor.role == "supplier":
        supplier = (
            await session.execute(select(Supplier).where(Supplier.user_id == user.id))
        ).scalar_one_or_none()
        if supplier:
            route_exists = await session.scalar(
                select(func.count(InquirySupplierRoute.id)).where(
                    InquirySupplierRoute.inquiry_id == inquiry.id,
                    InquirySupplierRoute.supplier_id == supplier.id,
                )
            )
            allowed = bool(route_exists)
    if not allowed:
        raise HTTPException(status_code=403, detail="Attachment is not available to this account")
    try:
        data = await run_in_threadpool(CloudStorageService().download_bytes, attachment.object_uri)
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail="Attachment content is unavailable") from error
    return Response(
        content=data,
        media_type=attachment.content_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "Content-Disposition": f'inline; filename="{_safe_attachment_name(attachment.filename)}"',
        },
    )


@router.get("/buyer/weekly-digest")
async def mobile_buyer_weekly_digest(
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_mobile_role(actor, "buyer")
    user = await _get_or_create_mobile_user(session, actor)
    buyer = await _ensure_buyer(session, user, actor)
    digest = await build_buyer_weekly_digest(session, buyer)
    await session.commit()
    return {
        "digest": (
            {"title": digest.title, "body": digest.body, "metrics": digest.metrics}
            if digest
            else None
        )
    }


@router.get("/supplier/leads")
async def mobile_supplier_leads(
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_mobile_role(actor, "supplier")
    user = await _get_or_create_mobile_user(session, actor)
    supplier = await _ensure_supplier(session, user, actor)
    quote_counts = _quote_count_subquery()
    rows = (
        await session.execute(
            select(InquirySupplierRoute, Inquiry, func.coalesce(quote_counts.c.quote_count, 0))
            .join(Inquiry, Inquiry.id == InquirySupplierRoute.inquiry_id)
            .outerjoin(quote_counts, quote_counts.c.inquiry_id == Inquiry.id)
            .where(InquirySupplierRoute.supplier_id == supplier.id)
            .order_by(InquirySupplierRoute.created_at.desc())
        )
    ).all()
    await session.commit()
    return {
        "leads": [
            _inquiry_dict(
                inquiry,
                int(count or 0),
                route.status,
                route.id,
                audience="supplier",
                supplier_id=supplier.id,
            )
            for route, inquiry, count in rows
        ]
    }


@router.get("/supplier/leads/{route_id}")
async def mobile_supplier_lead_detail(
    route_id: str,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_mobile_role(actor, "supplier")
    user = await _get_or_create_mobile_user(session, actor)
    supplier = await _ensure_supplier(session, user, actor)
    row = (
        await session.execute(
            select(InquirySupplierRoute, Inquiry)
            .join(Inquiry, Inquiry.id == InquirySupplierRoute.inquiry_id)
            .where(
                InquirySupplierRoute.id == route_id,
                InquirySupplierRoute.supplier_id == supplier.id,
            )
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Lead not found")
    route, inquiry = row
    quote = (
        await session.execute(
            select(Quote).where(
                Quote.inquiry_id == inquiry.id,
                Quote.supplier_id == supplier.id,
                Quote.is_current.is_(True),
            )
        )
    ).scalar_one_or_none()
    metadata = dict(inquiry.metadata_json or {})
    is_winning_supplier = (
        inquiry.status == InquiryStatus.supplier_selected
        and (metadata.get("confirmed_supplier_id") or metadata.get("selected_supplier_id")) == supplier.id
    )
    buyer_row = None
    if is_winning_supplier:
        buyer_row = (
            await session.execute(
                select(Buyer, User)
                .join(User, User.id == Buyer.user_id)
                .where(Buyer.id == inquiry.buyer_id)
            )
        ).first()
    buyer, buyer_user = buyer_row if buyer_row else (None, None)
    shared_contact = _shared_contact_dict(
        "buyer",
        buyer_user,
        buyer.business_name if buyer else None,
    )
    await session.commit()
    return {
        "lead": {
            **_inquiry_dict(
                inquiry,
                1 if quote else 0,
                route.status,
                route.id,
                audience="supplier",
                supplier_id=supplier.id,
            ),
            "attachments": await _inquiry_attachments(session, inquiry.id),
            "shared_contact": shared_contact,
        },
        "quote": _quote_dict(quote, supplier) if quote else None,
    }


@router.get("/work")
async def mobile_work(
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    buyer = await _ensure_buyer(session, user, actor) if actor.role == "buyer" else None
    supplier = await _ensure_supplier(session, user, actor) if actor.role == "supplier" else None

    quote_counts = (
        select(Quote.inquiry_id, func.count(Quote.id).label("quote_count"))
        .where(Quote.is_current.is_(True))
        .group_by(Quote.inquiry_id)
        .subquery()
    )
    buyer_rows = []
    if buyer:
        buyer_rows = (
            await session.execute(
                select(Inquiry, func.coalesce(quote_counts.c.quote_count, 0))
                .outerjoin(quote_counts, quote_counts.c.inquiry_id == Inquiry.id)
                .where(Inquiry.buyer_id == buyer.id)
                .order_by(Inquiry.created_at.desc())
            )
        ).all()

    supplier_rows = []
    if supplier:
        supplier_rows = (
            await session.execute(
                select(InquirySupplierRoute, Inquiry, func.coalesce(quote_counts.c.quote_count, 0))
                .join(Inquiry, Inquiry.id == InquirySupplierRoute.inquiry_id)
                .outerjoin(quote_counts, quote_counts.c.inquiry_id == Inquiry.id)
                .where(InquirySupplierRoute.supplier_id == supplier.id)
                .order_by(InquirySupplierRoute.created_at.desc())
            )
        ).all()

    await session.commit()
    return {
        "actor": {"role": actor.role, "buyer_id": buyer.id if buyer else None, "supplier_id": supplier.id if supplier else None},
        "buyer_work": [_inquiry_dict(inquiry, int(count or 0)) for inquiry, count in buyer_rows],
        "supplier_work": [
            _inquiry_dict(
                inquiry,
                int(count or 0),
                route.status,
                route.id,
                audience="supplier",
                supplier_id=supplier.id,
            )
            for route, inquiry, count in supplier_rows
        ],
    }


@router.post("/inquiries")
async def create_mobile_inquiry(
    payload: CreateInquiryPayload,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_mobile_role(actor, "buyer")
    parser_message = payload.message.strip()
    original_message = (
        payload.voice_input.transcript.strip()
        if payload.voice_input
        else parser_message
    )
    if looks_like_out_of_scope_request(parser_message):
        raise HTTPException(status_code=422, detail=out_of_scope_message(payload.message))
    gps = _clean_gps(payload.gps)
    if not gps:
        raise HTTPException(
            status_code=422,
            detail="Share your current location so Yaar can match nearby suppliers for this request.",
        )
    orchestrator = WorkflowOrchestrator()
    user = await _get_or_create_mobile_user(session, actor)
    buyer = await _ensure_buyer(session, user, actor)
    conversation = await orchestrator._get_or_create_conversation(session, user)

    if payload.idempotency_key:
        existing = (
            await session.execute(
                select(Inquiry).where(
                    Inquiry.buyer_id == buyer.id,
                    Inquiry.client_request_id == payload.idempotency_key,
                )
            )
        ).scalar_one_or_none()
        if existing:
            return {"inquiry": _inquiry_dict(existing), "workflow": None, "idempotent": True}

    intake_plan = await orchestrator.inquiry_extractor.build_intake_plan(
        InquiryExtractionInput(raw_message=parser_message, language=user.language),
        session=session,
    )
    scope = classify_inquiry_scope(
        parser_message,
        product_key=intake_plan.extraction.product_key,
        product_category=intake_plan.extraction.product_category,
        product_name=intake_plan.extraction.product_name,
    )
    if scope.status != "in_scope":
        raise HTTPException(status_code=422, detail=out_of_scope_message(payload.message))
    structured = dict(intake_plan.extraction.structured_json or {})
    structured["location"] = payload.location or structured.get("location") or "Shared map location"
    if payload.urgency:
        structured["urgency"] = payload.urgency
    missing_fields = (
        list(intake_plan.missing_spec_plan.missing_fields)
        if intake_plan.missing_spec_plan
        else [
            field
            for field, value in {
                "product": intake_plan.extraction.product_name,
                "quantity": structured.get("quantity"),
                "location": structured.get("location"),
            }.items()
            if not value
        ]
    )
    # GPS is captured before extraction, so the AI plan must not ask for the
    # same delivery location again just because it was absent from raw text.
    missing_fields = _remove_resolved_location_fields(missing_fields, gps)
    if not structured.get("location") and "location" not in missing_fields:
        missing_fields.append("location")

    inquiry = Inquiry(
        buyer_id=buyer.id,
        client_request_id=payload.idempotency_key,
        raw_message=original_message,
        structured_json=structured,
        status=(
            InquiryStatus.human_review
            if intake_plan.extraction.needs_human_review
            else InquiryStatus.ready_to_route if not missing_fields
            else InquiryStatus.missing_specs
        ),
        missing_fields=[] if intake_plan.extraction.needs_human_review else missing_fields,
        location=structured.get("location"),
        urgency=structured.get("urgency"),
        expires_at=orchestrator._expiry_for(structured.get("urgency")),
        metadata_json={
            "short_code": orchestrator._make_short_code(user.phone_e164, original_message),
            "product_category": intake_plan.extraction.product_category,
            "product_key": intake_plan.extraction.product_key,
            "catalog_product_id": intake_plan.extraction.catalog_product_id,
            "product_name": intake_plan.extraction.product_name,
            "raw_intake_plan": intake_plan.model_dump(mode="json"),
            "spec_schema_version": intake_plan.specification.schema_version if intake_plan.specification else None,
            "spec_schema_snapshot": intake_plan.specification.snapshot() if intake_plan.specification else None,
            "spec_prompt": (
                {
                    "field": "location",
                    "label": "Delivery area",
                    "question": "Which city or area should suppliers serve for this request?",
                    "options": [],
                    "input_type": "text",
                    "allow_custom": True,
                    "progress": {"current": 1, "total": 1, "remaining": 1},
                }
                if missing_fields == ["location"]
                else _spec_prompt_dict(intake_plan.missing_spec_plan, missing_fields)
            ),
            "source_channel": "app",
            "input_mode": "voice" if payload.voice_input else "typed",
            "voice_input": payload.voice_input.model_dump(mode="json") if payload.voice_input else None,
            "mobile_user_id": actor.user_id,
            "gps": gps,
            "scope_status": scope.status,
            "scope_reason": scope.reason,
            "needs_human_review": intake_plan.extraction.needs_human_review,
            "human_review_reason": (
                intake_plan.extraction.reason
                if intake_plan.extraction.needs_human_review
                else None
            ),
        },
    )
    session.add(inquiry)
    await session.flush()

    workflow = None
    if payload.auto_route and inquiry.status == InquiryStatus.ready_to_route:
        conversation.active_inquiry_id = inquiry.id
        workflow = await orchestrator._route_ready_inquiry(session, user, conversation, inquiry)

    source_id = f"mobile:create-inquiry:{inquiry.id}"
    await _queue_workflow_outbound(session, workflow, source_id)
    await session.commit()
    await _deliver_mobile_workflow(
        session,
        source_id,
        workflow.mobile_push_messages if workflow else None,
    )
    return {
        "inquiry": _inquiry_dict(inquiry),
        "workflow": {
            "handled": workflow.handled,
            "message": workflow.response_text,
            "outbound_count": len(workflow.extra_outbound_messages or []),
        } if workflow else None,
    }


@router.get("/inquiries/{inquiry_id}")
async def get_mobile_inquiry(
    inquiry_id: str,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get_or_create_mobile_user(session, actor)
    buyer = await _ensure_buyer(session, user, actor) if actor.role == "buyer" else None
    supplier = await _ensure_supplier(session, user, actor) if actor.role == "supplier" else None

    inquiry = await session.get(Inquiry, inquiry_id)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")

    supplier_route = None
    if supplier:
        supplier_route = (
            await session.execute(
                select(InquirySupplierRoute).where(
                    InquirySupplierRoute.inquiry_id == inquiry.id,
                    InquirySupplierRoute.supplier_id == supplier.id,
                )
            )
        ).scalar_one_or_none()
    if not buyer and not supplier:
        raise HTTPException(status_code=403, detail="Not authorized for this inquiry")
    if (not buyer or inquiry.buyer_id != buyer.id) and supplier_route is None:
        raise HTTPException(status_code=403, detail="Not authorized for this inquiry")

    quote_filters = [Quote.inquiry_id == inquiry.id, Quote.is_current.is_(True)]
    if (not buyer or inquiry.buyer_id != buyer.id) and supplier:
        quote_filters.append(Quote.supplier_id == supplier.id)

    quote_rows = (
        await session.execute(
            select(Quote, Supplier)
            .join(Supplier, Supplier.id == Quote.supplier_id)
            .where(*quote_filters)
            .order_by(Quote.price.asc().nulls_last(), Quote.created_at.asc())
        )
    ).all()
    await session.commit()
    return {
        "inquiry": _inquiry_dict(
            inquiry,
            len(quote_rows),
            supplier_route.status if supplier_route else None,
            supplier_route.id if supplier_route else None,
            audience="supplier" if supplier else "buyer",
        ),
        "quotes": [_quote_dict(quote, quote_supplier) for quote, quote_supplier in quote_rows],
    }


@router.post("/inquiries/{inquiry_id}/reorder")
async def reorder_mobile_inquiry(
    inquiry_id: str,
    payload: ReorderInquiryPayload,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _user, buyer, source = await _owned_buyer_inquiry(session, actor, inquiry_id)
    gps = _clean_gps(payload.gps)
    if not gps:
        raise HTTPException(status_code=422, detail="Share your current location before ordering again")
    reorder_key = payload.idempotency_key or f"app:{actor.user_id}:{source.id}:{uuid4().hex}"
    draft, idempotent = await create_reorder_draft(
        session,
        buyer,
        source,
        source_channel="app",
        idempotency_key=reorder_key,
        location=payload.location.strip(),
        gps=gps,
    )
    await session.commit()
    return {"inquiry": _inquiry_dict(draft), "idempotent": idempotent}


@router.post("/inquiries/{inquiry_id}/specs/answer")
async def answer_mobile_inquiry_spec(
    inquiry_id: str,
    payload: AnswerSpecPayload,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _user, _buyer, inquiry = await _owned_buyer_inquiry(session, actor, inquiry_id)
    if inquiry.status not in {
        InquiryStatus.draft_inquiry,
        InquiryStatus.missing_specs,
        InquiryStatus.ready_to_route,
        InquiryStatus.human_review,
    }:
        raise HTTPException(status_code=409, detail="Specifications cannot be changed after routing")

    try:
        value = validate_spec_value(payload.field, payload.value)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    current_prompt = (inquiry.metadata_json or {}).get("spec_prompt") or {}
    current_field = current_prompt.get("field")
    if current_field and payload.field != current_field:
        raise HTTPException(status_code=409, detail="This specification question has changed. Refresh and try again.")

    template = ProductTemplate.from_snapshot((inquiry.metadata_json or {}).get("spec_schema_snapshot"))
    if template and payload.field not in {"location", "product", "urgency"}:
        try:
            value = ProductSpecCatalog.from_templates([template]).validate_answer(template, payload.field, value)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    structured = dict(inquiry.structured_json or {})
    structured[payload.field] = value
    inquiry.structured_json = structured
    metadata = dict(inquiry.metadata_json or {})
    if payload.field == "product":
        product_name = str(value).strip()
        metadata["product_name"] = product_name
        metadata["product_key"] = "".join(
            character for character in product_name.lower().replace(" ", "_")
            if character.isalnum() or character == "_"
        )
    inquiry.metadata_json = metadata

    orchestrator = WorkflowOrchestrator()
    await _refresh_spec_plan(session, orchestrator, inquiry)
    mark_scope_metadata(inquiry)
    inquiry.location = str(structured.get("location") or inquiry.location or "") or None
    inquiry.urgency = str(structured.get("urgency") or inquiry.urgency or "") or None
    await session.commit()
    return {"inquiry": _inquiry_dict(inquiry)}


@router.patch("/inquiries/{inquiry_id}/specs")
async def update_mobile_inquiry_specs(
    inquiry_id: str,
    payload: UpdateSpecsPayload,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _user, _buyer, inquiry = await _owned_buyer_inquiry(session, actor, inquiry_id)
    if inquiry.status not in {
        InquiryStatus.draft_inquiry,
        InquiryStatus.missing_specs,
        InquiryStatus.ready_to_route,
        InquiryStatus.human_review,
    }:
        raise HTTPException(status_code=409, detail="Specifications cannot be changed after routing")

    structured = dict(inquiry.structured_json or {})
    template = ProductTemplate.from_snapshot((inquiry.metadata_json or {}).get("spec_schema_snapshot"))
    validator = ProductSpecCatalog.from_templates([template]) if template else None
    for raw_key, value in payload.specs.items():
        key = raw_key.strip().lower().replace(" ", "_")
        if not key or not key.replace("_", "").isalnum():
            raise HTTPException(status_code=422, detail=f"Invalid specification field: {raw_key}")
        if value is None or (isinstance(value, str) and not value.strip()):
            structured.pop(key, None)
        else:
            try:
                normalized = validate_spec_value(key, value)
                if template and validator and key not in {"location", "product", "urgency"}:
                    normalized = validator.validate_answer(template, key, normalized)
                structured[key] = normalized
            except ValueError as error:
                raise HTTPException(status_code=422, detail=f"{key}: {error}") from error
    inquiry.structured_json = structured

    orchestrator = WorkflowOrchestrator()
    await _refresh_spec_plan(session, orchestrator, inquiry)
    mark_scope_metadata(inquiry)
    inquiry.location = str(structured.get("location") or inquiry.location or "") or None
    inquiry.urgency = str(structured.get("urgency") or inquiry.urgency or "") or None
    await session.commit()
    return {"inquiry": _inquiry_dict(inquiry)}


@router.post("/inquiries/{inquiry_id}/approve")
async def approve_mobile_inquiry(
    inquiry_id: str,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user, _buyer, inquiry = await _owned_buyer_inquiry(session, actor, inquiry_id)
    source_id = f"mobile:approve-inquiry:{inquiry.id}"
    if inquiry.status in {
        InquiryStatus.routed_to_suppliers,
        InquiryStatus.waiting_for_quotes,
        InquiryStatus.quotes_ready,
        InquiryStatus.buyer_reviewing,
        InquiryStatus.supplier_selected,
    }:
        await deliver_pending_outbox(session, source_id)
        return {"inquiry": _inquiry_dict(inquiry), "idempotent": True}
    if inquiry.status not in {
        InquiryStatus.draft_inquiry,
        InquiryStatus.missing_specs,
        InquiryStatus.ready_to_route,
        InquiryStatus.human_review,
    }:
        raise HTTPException(status_code=409, detail="This request has already been routed")

    orchestrator = WorkflowOrchestrator()
    await _refresh_spec_plan(session, orchestrator, inquiry)
    mark_scope_metadata(inquiry)
    block_reason = routing_block_reason(inquiry)
    if block_reason:
        if not inquiry.missing_fields:
            inquiry.status = InquiryStatus.human_review
            await session.commit()
        raise HTTPException(status_code=409, detail=block_reason)

    inquiry.status = InquiryStatus.ready_to_route
    conversation = await orchestrator._get_or_create_conversation(session, user)
    conversation.active_inquiry_id = inquiry.id
    workflow = await orchestrator._route_ready_inquiry(session, user, conversation, inquiry)
    await _queue_workflow_outbound(session, workflow, source_id)
    await session.commit()
    await _deliver_mobile_workflow(session, source_id, workflow.mobile_push_messages)
    return {
        "inquiry": _inquiry_dict(inquiry),
        "workflow": {
            "handled": workflow.handled,
            "message": workflow.response_text,
            "outbound_count": len(workflow.extra_outbound_messages or []),
        },
    }


@router.post("/inquiries/{inquiry_id}/quote")
async def submit_mobile_quote(
    inquiry_id: str,
    payload: SubmitQuotePayload,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_mobile_role(actor, "supplier")
    user = await _get_or_create_mobile_user(session, actor)
    supplier = await _ensure_supplier(session, user, actor)
    inquiry = await session.get(Inquiry, inquiry_id, with_for_update=True)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    if inquiry.status not in QUOTEABLE_INQUIRY_STATUSES:
        raise HTTPException(status_code=409, detail="This inquiry is no longer accepting quotes")

    route = (
        await session.execute(
            select(InquirySupplierRoute)
            .where(
                InquirySupplierRoute.inquiry_id == inquiry.id,
                InquirySupplierRoute.supplier_id == supplier.id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if route is None:
        raise HTTPException(status_code=403, detail="This inquiry is not routed to this supplier")
    if route.status in {InquirySupplierRouteStatus.declined}:
        raise HTTPException(status_code=409, detail="This lead has already been declined")

    request_payload = payload.model_dump(mode="json", exclude={"idempotency_key"})
    request_fingerprint = sha1(
        json.dumps(request_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    source_id = (
        f"mobile:quote:{inquiry.id}:{supplier.id}:{payload.idempotency_key}:{request_fingerprint}"
        if payload.idempotency_key
        else f"mobile:quote:{inquiry.id}:{supplier.id}:{request_fingerprint}"
    )

    existing = (
        await session.execute(
            select(Quote)
            .where(Quote.inquiry_id == inquiry.id, Quote.supplier_id == supplier.id, Quote.is_current.is_(True))
            .with_for_update()
        )
    ).scalar_one_or_none()
    quote = existing or Quote(inquiry_id=inquiry.id, supplier_id=supplier.id, is_current=True)
    quote.raw_reply = payload.notes
    quote.structured_json = request_payload
    quote.price = payload.price
    quote.currency = "INR"
    quote.unit = payload.unit
    quote.availability = payload.availability
    quote.delivery_time = payload.delivery_time
    quote.minimum_order_qty = payload.minimum_order_qty
    quote.notes = payload.notes
    if not existing:
        session.add(quote)

    route.status = InquirySupplierRouteStatus.replied
    route.replied_at = datetime.now(UTC)
    inquiry.status = InquiryStatus.quotes_ready
    await session.flush()
    workflow = None
    buyer_phone = await (
        session.execute(
            select(User.phone)
            .join(Buyer, Buyer.user_id == User.id)
            .where(Buyer.id == inquiry.buyer_id)
        )
    )
    buyer_phone_value = buyer_phone.scalar_one_or_none()
    if buyer_phone_value:
        orchestrator = WorkflowOrchestrator()
        workflow = WorkflowResult(
            handled=True,
            extra_outbound_messages=[
                orchestrator._buyer_new_quote_message(inquiry, quote, buyer_phone_value),
            ],
            mobile_push_messages=[
                MobilePushMessage(
                    to_phone=buyer_phone_value,
                    title="New supplier quote",
                    body=f"A new quote is ready for {orchestrator._inquiry_code(inquiry)}.",
                    data={"event": "quote_received", "persona": "buyer", "inquiry_id": inquiry.id},
                    event_key=f"quote-received:{quote.id}",
                )
            ],
        )
    await _queue_workflow_outbound(session, workflow, source_id)
    await session.commit()
    await _deliver_mobile_workflow(
        session,
        source_id,
        workflow.mobile_push_messages if workflow else None,
    )
    return {
        "quote": _quote_dict(quote, supplier),
        "inquiry": _inquiry_dict(inquiry, audience="supplier"),
    }


@router.post("/quotes/{quote_id}/confirm")
async def confirm_mobile_quote(
    quote_id: str,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_mobile_role(actor, "buyer")
    user = await _get_or_create_mobile_user(session, actor)
    buyer = await _ensure_buyer(session, user, actor)
    row = (
        await session.execute(
            select(Quote, Inquiry, Supplier)
            .join(Inquiry, Inquiry.id == Quote.inquiry_id)
            .join(Supplier, Supplier.id == Quote.supplier_id)
            .where(Quote.id == quote_id, Quote.is_current.is_(True))
            .with_for_update()
        )
    ).first()
    if not row:
        raise HTTPException(status_code=404, detail="Quote not found")
    quote, inquiry, supplier = row
    source_id = f"mobile:confirm-quote:{quote.id}"
    if inquiry.buyer_id != buyer.id:
        raise HTTPException(status_code=403, detail="Not authorized to confirm this quote")

    metadata = dict(inquiry.metadata_json or {})
    selected_quote_id = metadata.get("selected_quote_id") or metadata.get("confirmed_quote_id")
    if inquiry.status == InquiryStatus.supplier_selected:
        if selected_quote_id == quote.id:
            supplier_user = await session.get(User, supplier.user_id)
            place = supplier_contact_place(supplier)
            await deliver_pending_outbox(session, source_id)
            return {
                "inquiry": {
                    **_inquiry_dict(inquiry),
                    "shared_contact": _shared_contact_dict(
                        "supplier",
                        supplier_user,
                        supplier.shop_name,
                        place.get("maps_url") if place else None,
                        place.get("formatted_address") if place else None,
                    ),
                },
                "quote": _quote_dict(quote, supplier),
                "idempotent": True,
            }
        raise HTTPException(status_code=409, detail="Another supplier is already confirmed for this inquiry")
    if inquiry.status not in {InquiryStatus.buyer_reviewing, InquiryStatus.quotes_ready}:
        raise HTTPException(status_code=409, detail="This inquiry is no longer in review")

    workflow = await WorkflowOrchestrator()._confirm_quote_selection(session, user, f"confirm_quote_{quote.id}", channel="app")
    if inquiry.status != InquiryStatus.supplier_selected:
        await session.rollback()
        raise HTTPException(status_code=409, detail=workflow.response_text or "Could not confirm this quote")
    supplier_user = await session.get(User, supplier.user_id)
    place = supplier_contact_place(supplier)
    await _queue_workflow_outbound(session, workflow, source_id)
    await session.commit()
    await _deliver_mobile_workflow(session, source_id, workflow.mobile_push_messages)
    return {
        "inquiry": {
            **_inquiry_dict(inquiry),
            "shared_contact": _shared_contact_dict(
                "supplier",
                supplier_user,
                supplier.shop_name,
                place.get("maps_url") if place else None,
                place.get("formatted_address") if place else None,
            ),
        },
        "quote": _quote_dict(quote, supplier),
    }


@router.post("/routes/{route_id}/decline")
async def decline_mobile_route(
    route_id: str,
    actor: MobileActor = Depends(_actor_from_headers),
    session: AsyncSession = Depends(get_session),
) -> dict:
    _require_mobile_role(actor, "supplier")
    user = await _get_or_create_mobile_user(session, actor)
    supplier = await _ensure_supplier(session, user, actor)
    route = await session.get(InquirySupplierRoute, route_id, with_for_update=True)
    if not route:
        raise HTTPException(status_code=404, detail="Route not found")
    if route.supplier_id != supplier.id:
        raise HTTPException(status_code=403, detail="Not authorized for this route")
    inquiry = await session.get(Inquiry, route.inquiry_id)
    if inquiry and inquiry.status not in QUOTEABLE_INQUIRY_STATUSES:
        raise HTTPException(status_code=409, detail="This inquiry is no longer accepting supplier responses")
    if route.status == InquirySupplierRouteStatus.replied:
        raise HTTPException(status_code=409, detail="A submitted quote cannot be declined")
    route.status = InquirySupplierRouteStatus.declined
    route.replied_at = datetime.now(UTC)
    await session.commit()
    return {"route_id": route.id, "status": route.status}
