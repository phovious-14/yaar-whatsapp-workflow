from datetime import datetime, UTC, timezone, timedelta
import asyncio
from collections import defaultdict, deque
import hmac
import hashlib
import json
import secrets
import time
from typing import Any, Literal
from uuid import UUID, uuid4
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, and_, or_, func, delete, update, text
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.core.config import settings
from app.core.phone import PhoneNormalizationError, normalize_phone, phone_lookup_values
from app.core.database import get_session
from app.core.queue import outbound_queue
from app.models.user import User, Buyer, Supplier, UserRole
from app.models.supplier_place import SupplierPlace

async def _enqueue_outbound_message(task_name: str, *args):
    if outbound_queue is not None:
        outbound_queue.enqueue(task_name, *args)
    else:
        # We are in production, call the handler directly inline
        from app.workers.tasks import _send_buyer_message, _send_interactive_message
        if task_name == "app.workers.tasks.send_buyer_message":
            await _send_buyer_message(args[0], args[1])
        elif task_name == "app.workers.tasks.send_interactive_message":
            to_phone = args[0]
            body = args[1]
            buttons = args[2]
            rows = args[3] if len(args) > 3 else []
            list_button_text = args[4] if len(args) > 4 else "Choose"
            await _send_interactive_message(to_phone, body, buttons, rows, list_button_text)
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.quote import Quote
from app.models.message_log import MessageLog, MessageDirection
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.support_request import SupportRequest, SupportRequestStatus
from app.models.support_message import SupportMessage, SupportMessageSender
from app.models.audit import AuditLog
from app.models.whatsapp_routing_rule import WhatsAppRoutingRule
from app.models.credit import SupplierCreditTransaction, SupplierPaymentTransaction
from app.models.conversation import ConversationState
from app.models.outbox import OutboundMessageOutbox, OutboxStatus
from app.services.mobile_push import MobilePushMessage, dispatch_mobile_pushes
from app.services.fastener_catalog import (
    BUSINESS_TYPES,
    catalog_selection_from_values,
    product_keys_from_ids,
    product_names_from_ids,
    public_onboarding_options,
)
from app.services.inquiry_policy import ROUTABLE_INQUIRY_STATUSES, TERMINAL_INQUIRY_STATUSES, mark_scope_metadata, routing_block_reason
from app.services.inquiry_scope import validate_spec_value
from app.services.outbox import deliver_pending_outbox, interaction_payload, queue_outbox_message
from app.services.whatsapp_routing_registry import whatsapp_routing_registry
from app.services.production_tester_directory import load_production_testers
from app.services.supplier_product_offerings import (
    capability_map_for_suppliers,
    replace_supplier_offerings,
    supplier_offering_details,
    sync_supplier_offerings,
)
from app.services.supplier_places import (
    primary_supplier_place,
    resolve_google_maps_place,
    supplier_place_dict,
    upsert_primary_supplier_place,
)
from app.schemas.interaction import ListRow, OutboundInteraction
from app.agentic.inquiry_extractor import InquiryExtractorAgent, InquiryExtractionInput
from app.agentic.supplier_matcher import SupplierCandidate, SupplierMatchInput

router = APIRouter()
logger = structlog.get_logger(__name__)
_login_attempts: dict[str, deque[float]] = defaultdict(deque)
_login_attempts_lock = asyncio.Lock()


def _audit_admin(
    session: AsyncSession,
    event_name: str,
    entity_type: str,
    entity_id: str,
    metadata: dict | None = None,
) -> None:
    session.add(
        AuditLog(
            actor_user_id=None,
            entity_type=entity_type,
            entity_id=entity_id,
            event_name=event_name,
            description="Admin console action",
            metadata_json={"actor": "admin", **(metadata or {})},
        )
    )


def _clean_gps(value: dict[str, float | int | str] | None) -> dict[str, float] | None:
    if not value:
        return None
    try:
        latitude = float(value["latitude"])
        longitude = float(value["longitude"])
    except (KeyError, TypeError, ValueError):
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


class AdminLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=512)


class SupportResponsePayload(BaseModel):
    response: str = Field(min_length=2, max_length=4000)
    assigned_to: str | None = Field(default=None, max_length=160)
    resolve: bool = False


class UpdateInquiryFieldsPayload(BaseModel):
    structured_json: dict[str, Any] | None = None
    missing_fields: list[str] | None = None
    status: InquiryStatus | None = None


class ApproveFeedbackSpecPayload(BaseModel):
    spec_key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")


class ProductSpecificationDraftPayload(BaseModel):
    category_key: Literal["fasteners"] = "fasteners"
    product_key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,79}$")
    product_name: str = Field(min_length=2, max_length=180)
    aliases: list[str] = Field(default_factory=list, max_length=100)
    fields: list[dict[str, Any]] = Field(min_length=1, max_length=100)
    source_summary: str | None = Field(default=None, max_length=2000)


class GenerateSpecificationFromResourcePayload(BaseModel):
    product_key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,79}$")
    product_name: str = Field(min_length=2, max_length=180)
    aliases: list[str] = Field(default_factory=list, max_length=100)


class PreviewSpecificationPayload(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)


class RouteSuppliersPayload(BaseModel):
    supplier_ids: list[str] = Field(min_length=1, max_length=50)


class UpdateQuotePayload(BaseModel):
    price: float | None = Field(default=None, gt=0, le=999_999_999)
    availability: str | None = Field(default=None, min_length=1, max_length=120)
    delivery_time: str | None = Field(default=None, min_length=1, max_length=160)
    notes: str | None = Field(default=None, max_length=2000)
    parse_status: Literal["valid", "incomplete", "needs_review"] | None = None


class ResolveGoogleMapsPlacePayload(BaseModel):
    url: str = Field(min_length=12, max_length=2000)


class SupplierPlacePayload(BaseModel):
    provider: str = Field(default="manual", max_length=40)
    provider_place_id: str | None = Field(default=None, max_length=255)
    source_url: str | None = Field(default=None, max_length=2000)
    maps_url: str | None = Field(default=None, max_length=2000)
    display_name: str | None = Field(default=None, max_length=240)
    formatted_address: str | None = Field(default=None, max_length=1000)
    area: str | None = Field(default=None, max_length=180)
    city: str | None = Field(default=None, max_length=180)
    state: str | None = Field(default=None, max_length=180)
    postal_code: str | None = Field(default=None, max_length=24)
    country_code: str | None = Field(default=None, max_length=8)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class QuoteClarificationPayload(BaseModel):
    message: str = Field(min_length=2, max_length=1000)


class CreateSupplierPayload(BaseModel):
    phone: str = Field(min_length=8, max_length=24)
    shop_name: str = Field(min_length=1, max_length=180)
    contact_name: str | None = Field(default=None, max_length=160)
    location: str | None = Field(default=None, max_length=180)
    gps: dict[str, float | int | str] | None = None
    service_radius_km: int = Field(default=50, ge=1, le=500)
    place: SupplierPlacePayload | None = None
    categories: list[str] = Field(default_factory=list, max_length=100)
    products: list[str] = Field(default_factory=list, max_length=200)
    product_ids: list[str] = Field(default_factory=list, max_length=100)
    product_capabilities: dict[str, dict[str, Any]] = Field(default_factory=dict)
    custom_products: list[str] = Field(default_factory=list, max_length=25)
    materials: list[str] = Field(default_factory=list, max_length=100)
    minimum_order_qty: int | None = Field(default=None, ge=1, le=999_999_999)
    delivery_available: bool = False
    cities_served: list[str] = Field(default_factory=list, max_length=100)
    is_active: bool | None = None
    action: Literal["save_draft", "activate"] = "activate"
    onboarding_step: int = Field(default=0, ge=0, le=3)
    business_type: str | None = Field(default=None, max_length=40)
    gstin: str | None = Field(default=None, max_length=15)
    notes: str | None = Field(default=None, max_length=4000)


class UpdateSupplierPayload(BaseModel):
    shop_name: str | None = Field(default=None, min_length=1, max_length=180)
    contact_name: str | None = Field(default=None, max_length=160)
    location: str | None = Field(default=None, max_length=180)
    gps: dict[str, float | int | str] | None = None
    service_radius_km: int | None = Field(default=None, ge=1, le=500)
    place: SupplierPlacePayload | None = None
    categories: list[str] | None = Field(default=None, max_length=100)
    products: list[str] | None = Field(default=None, max_length=200)
    product_ids: list[str] | None = Field(default=None, max_length=100)
    product_capabilities: dict[str, dict[str, Any]] | None = None
    custom_products: list[str] | None = Field(default=None, max_length=25)
    materials: list[str] | None = Field(default=None, max_length=100)
    minimum_order_qty: int | None = Field(default=None, ge=1, le=999_999_999)
    delivery_available: bool | None = None
    cities_served: list[str] | None = Field(default=None, max_length=100)
    is_active: bool | None = None
    notes: str | None = Field(default=None, max_length=4000)
    response_score: float | None = Field(default=None, ge=0, le=100)
    quote_quality_score: float | None = Field(default=None, ge=0, le=100)
    action: Literal["save_draft", "activate"] | None = None
    onboarding_step: int | None = Field(default=None, ge=0, le=3)
    business_type: str | None = Field(default=None, max_length=40)
    gstin: str | None = Field(default=None, max_length=15)


class SupplierProductOfferingPayload(BaseModel):
    catalog_product_id: str = Field(min_length=1, max_length=120)
    capabilities: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True
    notes: str | None = Field(default=None, max_length=2000)


class ReplaceSupplierProductOfferingsPayload(BaseModel):
    offerings: list[SupplierProductOfferingPayload] = Field(min_length=1, max_length=100)


class CreateWhatsAppRoutingRulePayload(BaseModel):
    country_code: str = Field(default="91", min_length=1, max_length=5)
    national_number: str = Field(min_length=6, max_length=20)
    label: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)
    expires_at: datetime | None = None
    confirm_staging_identity: bool = False


class BulkWhatsAppRoutingRulesPayload(BaseModel):
    country_code: str = Field(default="91", min_length=1, max_length=5)
    numbers: list[str] = Field(min_length=1, max_length=100)
    label: str | None = Field(default=None, max_length=120)
    expires_at: datetime | None = None
    confirm_staging_identity: bool = False


class UpdateWhatsAppRoutingRulePayload(BaseModel):
    label: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)
    enabled: bool | None = None
    expires_at: datetime | None = None
    clear_expiry: bool = False


class CheckWhatsAppRoutingPayload(BaseModel):
    country_code: str = Field(default="91", min_length=1, max_length=5)
    national_number: str = Field(min_length=6, max_length=20)


class ReleaseWhatsAppRoutingRulePayload(BaseModel):
    confirm_no_active_staging_work: bool = False
    notes: str = Field(min_length=3, max_length=1000)


def _require_production_routing_environment() -> None:
    if settings.app_env != "production":
        raise HTTPException(
            status_code=409,
            detail="WhatsApp test routing is controlled by the production ingress",
        )


def _routing_phone_parts(country_code: str, national_number: str) -> tuple[str, str, str]:
    country_digits = "".join(character for character in country_code if character.isdigit())
    national_digits = "".join(character for character in national_number if character.isdigit())
    if national_digits.startswith("0"):
        national_digits = national_digits[1:]
    if not 1 <= len(country_digits) <= 4 or not 6 <= len(national_digits) <= 14:
        raise HTTPException(status_code=422, detail="Enter a valid country code and WhatsApp number")
    try:
        phone_e164 = normalize_phone(f"{country_digits}{national_digits}", country_digits)
    except PhoneNormalizationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return country_digits, national_digits, phone_e164


def _validated_expiry(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        raise HTTPException(status_code=422, detail="Expiry must include a timezone")
    normalized = value.astimezone(UTC)
    if normalized <= datetime.now(UTC):
        raise HTTPException(status_code=422, detail="Expiry must be in the future")
    return normalized


def _routing_rule_dict(rule: WhatsAppRoutingRule) -> dict:
    now = datetime.now(UTC)
    expired = bool(rule.expires_at and rule.expires_at <= now)
    released = bool(rule.released_at or rule.target_environment == "production")
    state = "production" if released else "staging" if rule.enabled and not expired else "quarantined"
    expires_soon = bool(
        rule.expires_at
        and not expired
        and rule.expires_at <= now + timedelta(days=3)
    )
    return {
        "id": rule.id,
        "country_code": rule.country_code,
        "national_number": rule.national_number,
        "phone_e164": rule.phone_e164,
        "target_environment": rule.target_environment,
        "label": rule.label,
        "notes": rule.notes,
        "enabled": rule.enabled,
        "expired": expired,
        "expires_soon": expires_soon,
        "effective": state == "staging" and rule.deleted_at is None,
        "routing_state": state,
        "expires_at": rule.expires_at.isoformat() if rule.expires_at else None,
        "released_at": rule.released_at.isoformat() if rule.released_at else None,
        "released_by": rule.released_by,
        "release_notes": rule.release_notes,
        "status_forward_until": (
            rule.status_forward_until.isoformat() if rule.status_forward_until else None
        ),
        "created_at": rule.created_at.isoformat() if rule.created_at else None,
        "updated_at": rule.updated_at.isoformat() if rule.updated_at else None,
    }

# Custom secure signature methods for session cookies without external itsdangerous dependency
def sign_data(data: str, secret: str) -> str:
    signature = hmac.new(secret.encode("utf-8"), data.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{data}.{signature}"

def verify_signature(signed_data: str, secret: str) -> str | None:
    try:
        data, signature = signed_data.rsplit(".", 1)
        expected_signature = hmac.new(secret.encode("utf-8"), data.encode("utf-8"), hashlib.sha256).hexdigest()
        if hmac.compare_digest(signature, expected_signature):
            return data
    except Exception:
        pass
    return None

def check_admin_auth(request: Request) -> bool:
    cookie = request.cookies.get("admin_session")
    if not cookie:
        raise HTTPException(status_code=401, detail="Unauthorized")
    
    verified = verify_signature(cookie, settings.secret_key)
    if not verified:
        raise HTTPException(status_code=401, detail="Unauthorized")
        
    try:
        data = json.loads(verified)
        # Verify session timestamp
        exp = data.get("exp")
        if not exp or datetime.now(UTC).timestamp() > exp:
            raise HTTPException(status_code=401, detail="Session expired")
            
        if data.get("admin_authenticated") is True:
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                csrf_cookie = request.cookies.get("admin_csrf")
                csrf_header = request.headers.get("X-CSRF-Token")
                session_csrf = data.get("csrf")
                if (
                    not csrf_cookie
                    or not csrf_header
                    or not session_csrf
                    or not hmac.compare_digest(csrf_cookie, csrf_header)
                    or not hmac.compare_digest(csrf_cookie, session_csrf)
                ):
                    raise HTTPException(status_code=403, detail="Invalid CSRF token")
            return True
    except HTTPException:
        raise
    except Exception:
        pass
        
    raise HTTPException(status_code=401, detail="Unauthorized")

# API Routes
@router.post("/admin/api/login")
async def admin_login(request: Request, data: AdminLoginRequest):
    client_ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    async with _login_attempts_lock:
        attempts = _login_attempts[client_ip]
        window_start = now - settings.admin_login_window_seconds
        while attempts and attempts[0] < window_start:
            attempts.popleft()
        if len(attempts) >= settings.admin_login_max_attempts:
            raise HTTPException(status_code=429, detail="Too many login attempts")

    username_ok = hmac.compare_digest(data.username, settings.admin_username)
    password_ok = hmac.compare_digest(data.password, settings.admin_password)
    if username_ok and password_ok:
        async with _login_attempts_lock:
            _login_attempts.pop(client_ip, None)
        # Set session duration to 12 hours
        expiration = datetime.now(UTC) + timedelta(hours=12)
        csrf_token = secrets.token_urlsafe(32)
        session_str = json.dumps({
            "admin_authenticated": True,
            "exp": expiration.timestamp(),
            "csrf": csrf_token,
            "nonce": secrets.token_urlsafe(16),
        })
        signed_cookie = sign_data(session_str, settings.secret_key)
        
        response = JSONResponse({"status": "success"})
        response.set_cookie(
            key="admin_session",
            value=signed_cookie,
            httponly=True,
            samesite="strict",
            secure=settings.app_env != "local",
            max_age=12 * 60 * 60,
            path="/",
        )
        response.set_cookie(
            key="admin_csrf",
            value=csrf_token,
            httponly=False,
            samesite="strict",
            secure=settings.app_env != "local",
            max_age=12 * 60 * 60,
            path="/",
        )
        return response
    async with _login_attempts_lock:
        _login_attempts[client_ip].append(now)
    raise HTTPException(status_code=401, detail="Invalid credentials")

@router.post("/admin/api/logout")
async def admin_logout(
    request: Request,
    authenticated: bool = Depends(check_admin_auth),
):
    response = JSONResponse({"status": "success"})
    response.delete_cookie("admin_session", path="/")
    response.delete_cookie("admin_csrf", path="/")
    return response

@router.get("/admin/api/check-auth")
async def check_auth_status(request: Request):
    cookie = request.cookies.get("admin_session")
    if not cookie:
        return {"authenticated": False}
    verified = verify_signature(cookie, settings.secret_key)
    if not verified:
        return {"authenticated": False}
    try:
        data = json.loads(verified)
        exp = data.get("exp")
        if not exp or datetime.now(UTC).timestamp() > exp:
            return {"authenticated": False}
        return {"authenticated": data.get("admin_authenticated", False)}
    except Exception:
        return {"authenticated": False}

@router.get("/admin/api/dashboard")
async def get_dashboard(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    # Total inquiries
    total_inquiries = (await session.execute(select(func.count()).select_from(Inquiry))).scalar() or 0
    # Open inquiries
    open_inquiries = (await session.execute(
        select(func.count())
        .select_from(Inquiry)
        .where(Inquiry.status.notin_([InquiryStatus.closed, InquiryStatus.cancelled, InquiryStatus.expired]))
    )).scalar() or 0
    
    # Diffs for quotes received today
    ist = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.now(ist)
    today_start_ist = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_utc = today_start_ist.astimezone(timezone.utc)
    
    quotes_today = (await session.execute(
        select(func.count())
        .select_from(Quote)
        .where(Quote.created_at >= today_start_utc, Quote.is_current.is_(True))
    )).scalar() or 0
    
    # Active suppliers
    suppliers_onboarded = (await session.execute(
        select(func.count()).select_from(Supplier).where(Supplier.is_active == True)
    )).scalar() or 0
    
    # Buyer inquiries today
    buyer_inquiries_today = (await session.execute(
        select(func.count())
        .select_from(Inquiry)
        .where(Inquiry.created_at >= today_start_utc)
    )).scalar() or 0
    
    # Average response time
    routes_stmt = select(InquirySupplierRoute.sent_at, InquirySupplierRoute.replied_at).where(
        InquirySupplierRoute.replied_at.isnot(None)
    )
    routes = (await session.execute(routes_stmt)).all()
    if routes:
        total_diff = sum((r.replied_at - r.sent_at).total_seconds() for r in routes)
        avg_response_minutes = round((total_diff / len(routes)) / 60, 1)
    else:
        avg_response_minutes = 0.0
        
    # Inquiries waiting for supplier replies
    waiting_replies = (await session.execute(
        select(func.count())
        .select_from(Inquiry)
        .where(Inquiry.status.in_([InquiryStatus.waiting_for_quotes, InquiryStatus.routed_to_suppliers]))
    )).scalar() or 0
    
    # Inquiries needing human review
    human_review_count = (await session.execute(
        select(func.count()).select_from(Inquiry).where(Inquiry.status == InquiryStatus.human_review)
    )).scalar() or 0
    
    # Pending supplier registrations
    pending_suppliers = (await session.execute(
        select(func.count())
        .select_from(Supplier)
        .where(
            or_(
                Supplier.metadata_json["verification_status"].astext.is_(None),
                Supplier.metadata_json["verification_status"].astext != "approved"
            )
        )
    )).scalar() or 0
    
    # Total buyers count
    total_buyers = (await session.execute(select(func.count()).select_from(Buyer))).scalar() or 0
    routed_inquiries = (await session.execute(
        select(func.count(func.distinct(InquirySupplierRoute.inquiry_id)))
    )).scalar() or 0
    inquiries_with_quotes = (await session.execute(
        select(func.count(func.distinct(Quote.inquiry_id))).where(Quote.is_current.is_(True))
    )).scalar() or 0
    completed_inquiries = (await session.execute(
        select(func.count()).select_from(Inquiry).where(Inquiry.status == InquiryStatus.supplier_selected)
    )).scalar() or 0
    total_current_quotes = (await session.execute(
        select(func.count()).select_from(Quote).where(Quote.is_current.is_(True))
    )).scalar() or 0
    
    return {
        "total_inquiries": total_inquiries,
        "open_inquiries": open_inquiries,
        "inquiries_waiting_for_supplier_replies": waiting_replies,
        "quotes_received_today": quotes_today,
        "suppliers_onboarded": suppliers_onboarded,
        "buyer_inquiries_today": buyer_inquiries_today,
        "average_supplier_response_time": f"{avg_response_minutes} min",
        "inquiries_needing_human_review": human_review_count,
        "pending_supplier_registrations": pending_suppliers,
        "total_buyers": total_buyers,
        "routed_inquiries": routed_inquiries,
        "inquiries_with_quotes": inquiries_with_quotes,
        "completed_inquiries": completed_inquiries,
        "total_current_quotes": total_current_quotes,
        "routing_yield_percent": round((routed_inquiries / total_inquiries) * 100, 1) if total_inquiries else 0,
        "quote_response_percent": round((inquiries_with_quotes / routed_inquiries) * 100, 1) if routed_inquiries else 0,
    }

@router.get("/admin/api/inquiries")
async def get_inquiries(
    status: str | None = None,
    urgency: str | None = None,
    category: str | None = None,
    location: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    human_review_only: bool = False,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    quotes_sub = (
        select(Quote.inquiry_id, func.count(Quote.id).label("quote_count"))
        .where(Quote.is_current.is_(True))
        .group_by(Quote.inquiry_id)
        .subquery()
    )
    stmt = select(
        Inquiry, Buyer, User, func.coalesce(quotes_sub.c.quote_count, 0)
    ).join(
        Buyer, Buyer.id == Inquiry.buyer_id
    ).join(
        User, User.id == Buyer.user_id
    ).outerjoin(
        quotes_sub, quotes_sub.c.inquiry_id == Inquiry.id
    )
    
    filters = []
    if status:
        filters.append(Inquiry.status == status)
    if urgency:
        filters.append(Inquiry.urgency == urgency)
    if category:
        filters.append(
            or_(
                Inquiry.structured_json["product_category"].astext == category,
                Inquiry.metadata_json["product_category"].astext == category,
                Inquiry.metadata_json["product_key"].astext == category
            )
        )
    if location:
        filters.append(Inquiry.location.ilike(f"%{location}%"))
    if human_review_only:
        filters.append(Inquiry.status == InquiryStatus.human_review)
    if start_date:
        filters.append(Inquiry.created_at >= datetime.fromisoformat(start_date))
    if end_date:
        end_dt = datetime.fromisoformat(end_date) + timedelta(days=1)
        filters.append(Inquiry.created_at < end_dt)
        
    if filters:
        stmt = stmt.where(and_(*filters))
        
    stmt = stmt.order_by(Inquiry.created_at.desc())
    results = (await session.execute(stmt)).all()
    
    return [
        {
            "id": i.id,
            "short_code": (i.metadata_json or {}).get("short_code") or f"YQ-{i.id[:6].upper()}",
            "buyer_name": u.name or b.business_name,
            "buyer_phone": u.phone,
            "product_category": (i.structured_json or {}).get("product_category") or (i.metadata_json or {}).get("product_category") or "Unknown",
            "product_name": (i.structured_json or {}).get("product_name") or (i.metadata_json or {}).get("product_name") or i.structured_json.get("product_key") or "fasteners",
            "quantity": (i.structured_json or {}).get("quantity") or 0,
            "location": i.location,
            "status": i.status,
            "urgency": i.urgency,
            "created_at": i.created_at,
            "quotes_received": count
        }
        for i, b, u, count in results
    ]

@router.get("/admin/api/inquiries/{id}")
async def get_inquiry_detail(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    stmt = select(Inquiry, Buyer, User).join(Buyer, Buyer.id == Inquiry.buyer_id).join(User, User.id == Buyer.user_id).where(Inquiry.id == id)
    result = (await session.execute(stmt)).one_or_none()
    if not result:
        raise HTTPException(status_code=404, detail="Inquiry not found")
        
    inquiry, buyer, user = result
    
    # Routed suppliers
    routes_stmt = select(InquirySupplierRoute, Supplier, User).join(
        Supplier, Supplier.id == InquirySupplierRoute.supplier_id
    ).join(
        User, User.id == Supplier.user_id
    ).where(
        InquirySupplierRoute.inquiry_id == id
    ).order_by(InquirySupplierRoute.created_at.asc())
    routes_result = (await session.execute(routes_stmt)).all()
    
    routed_suppliers = [
        {
            "route_id": r.id,
            "supplier_id": s.id,
            "shop_name": s.shop_name,
            "phone": u.phone,
            "status": r.status,
            "sent_at": r.sent_at,
            "replied_at": r.replied_at,
            "retry_count": r.retry_count,
            "last_error": r.last_error,
            "delivery_status": (r.metadata_json or {}).get("delivery_status"),
            "delivery_attempts": (r.metadata_json or {}).get("delivery_attempts", 0),
        }
        for r, s, u in routes_result
    ]
    
    # Quotes received
    quotes_stmt = (
        select(Quote, Supplier)
        .join(Supplier, Supplier.id == Quote.supplier_id)
        .where(Quote.inquiry_id == id, Quote.is_current.is_(True))
        .order_by(Quote.created_at.desc())
    )
    quotes_result = (await session.execute(quotes_stmt)).all()
    
    quotes_received = [
        {
            "quote_id": q.id,
            "supplier_id": s.id,
            "supplier_name": s.shop_name,
            "raw_reply": q.raw_reply,
            "price": float(q.price) if q.price is not None else None,
            "currency": q.currency,
            "unit": q.unit,
            "availability": q.availability,
            "delivery_time": q.delivery_time,
            "minimum_order_qty": q.minimum_order_qty,
            "notes": q.notes,
            "created_at": q.created_at,
            "parse_status": q.structured_json.get("response_type") or "valid"
        }
        for q, s in quotes_result
    ]
    
    # Message logs
    msg_stmt = select(MessageLog).where(
        or_(
            MessageLog.inquiry_id == id,
            MessageLog.phone == user.phone
        )
    ).order_by(MessageLog.created_at.asc())
    msg_result = (await session.execute(msg_stmt)).scalars().all()
    
    message_logs = [
        {
            "id": m.id,
            "direction": m.direction,
            "phone": m.phone,
            "role": m.role,
            "message_type": m.message_type,
            "text": m.text,
            "processed": m.processed,
            "provider_status": m.provider_status,
            "created_at": m.created_at
        }
        for m in msg_result
    ]
    
    return {
        "inquiry": {
            "id": inquiry.id,
            "short_code": (inquiry.metadata_json or {}).get("short_code") or f"YQ-{inquiry.id[:6].upper()}",
            "raw_message": inquiry.raw_message,
            "structured_json": inquiry.structured_json,
            "status": inquiry.status,
            "missing_fields": inquiry.missing_fields,
            "location": inquiry.location,
            "urgency": inquiry.urgency,
            "expires_at": inquiry.expires_at,
            "created_at": inquiry.created_at,
            "metadata_json": inquiry.metadata_json
        },
        "buyer": {
            "id": buyer.id,
            "business_name": buyer.business_name,
            "location": buyer.location,
            "industry_type": buyer.industry_type,
            "name": user.name,
            "phone": user.phone
        },
        "routed_suppliers": routed_suppliers,
        "quotes": quotes_received,
        "message_logs": message_logs
    }

@router.post("/admin/api/inquiries/{id}/update-fields")
async def update_inquiry_fields(
    id: str,
    data: UpdateInquiryFieldsPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id, with_for_update=True)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
        
    if inquiry.status in TERMINAL_INQUIRY_STATUSES:
        raise HTTPException(status_code=409, detail="Closed inquiries cannot be edited")

    if data.structured_json is not None:
        validated: dict[str, Any] = {}
        for raw_key, raw_value in data.structured_json.items():
            key = raw_key.strip().lower().replace(" ", "_")
            if not key or not key.replace("_", "").isalnum():
                raise HTTPException(status_code=422, detail=f"Invalid specification field: {raw_key}")
            try:
                validated[key] = validate_spec_value(key, raw_value)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=f"{key}: {error}") from error
        inquiry.structured_json = validated
        inquiry.location = str(validated.get("location") or "") or None
        inquiry.urgency = str(validated.get("urgency") or "") or None
            
    if data.missing_fields is not None:
        inquiry.missing_fields = [
            field.strip().lower().replace(" ", "_")
            for field in data.missing_fields
            if field.strip()
        ]
        
    if data.status is not None:
        if data.status not in ROUTABLE_INQUIRY_STATUSES:
            raise HTTPException(status_code=422, detail="Use the dedicated route, close, or confirmation action for this status")
        inquiry.status = data.status
    mark_scope_metadata(inquiry)
    _audit_admin(session, "inquiry_fields_updated", "inquiry", inquiry.id, {"status": str(inquiry.status)})
        
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(inquiry, "structured_json")
    flag_modified(inquiry, "missing_fields")
    
    await session.commit()
    return {"status": "success", "inquiry": {"id": inquiry.id, "status": inquiry.status, "structured_json": inquiry.structured_json}}


@router.post("/admin/api/inquiries/{id}/approve-feedback-spec")
async def approve_feedback_spec(
    id: str,
    data: ApproveFeedbackSpecPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id, with_for_update=True)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    if inquiry.status in TERMINAL_INQUIRY_STATUSES:
        raise HTTPException(status_code=409, detail="This inquiry is already closed")
        
    spec_key = data.spec_key
    if spec_key == "custom_spec":
        raise HTTPException(status_code=422, detail="Give this specification a technical field name before approval")
        
    product_key = (inquiry.metadata_json or {}).get("product_key")
    if not product_key:
        raise HTTPException(status_code=400, detail="Product key not found in inquiry metadata")

    submitted_feedback = (inquiry.metadata_json or {}).get("feedback_specs") or {}
    if spec_key not in submitted_feedback:
        raise HTTPException(status_code=422, detail="This field was not submitted with the inquiry")
    try:
        validate_spec_value(spec_key, submitted_feedback[spec_key])
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
        
    from app.models.product_spec import ProductSpecification
    stmt = select(ProductSpecification).where(ProductSpecification.product_key == product_key)
    res = await session.execute(stmt)
    row = res.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Product specification template not found")
        
    from app.services.product_specifications import save_draft, specification_detail

    detail = await specification_detail(session, row.id)
    versions = detail.get("versions", []) if detail else []
    base_version = next((version for version in versions if version["status"] == "draft"), None)
    if not base_version:
        base_version = next((version for version in versions if version["status"] == "published"), None)
    fields = list(base_version.get("fields", [])) if base_version else list(row.fields or [])
    if spec_key not in {field.get("key") for field in fields}:
        label = spec_key.replace("_", " ").title()
        fields.append({
            "key": spec_key,
            "label": label,
            "question": f"What {label.lower()} do you need?",
            "requirement_level": "required",
            "input_type": "text",
            "options": [],
            "allow_custom": True,
            "allow_unknown": False,
            "asked_from": "buyer",
            "is_active": True,
        })
        await save_draft(
            session,
            category_key=row.category_key,
            product_key=row.product_key,
            product_name=(base_version or {}).get("product_name") or row.product_name,
            aliases=(base_version or {}).get("aliases") or row.aliases or [],
            fields=fields,
            source_summary=f"Admin feedback proposal from inquiry {inquiry.id}. Review before publishing.",
        )
        
    inquiry_meta = dict(inquiry.metadata_json or {})
    feedback_specs = inquiry_meta.get("feedback_specs", {})
    if spec_key in feedback_specs:
        inquiry_meta["feedback_approved"] = True
        inquiry_meta["feedback_approved_spec_keys"] = inquiry_meta.get("feedback_approved_spec_keys", []) + [spec_key]
        inquiry.metadata_json = inquiry_meta
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(inquiry, "metadata_json")
    _audit_admin(session, "feedback_spec_approved", "inquiry", inquiry.id, {"spec_key": spec_key, "product_key": product_key})
        
    await session.commit()
    return {"status": "success", "message": f"Feedback specification '{spec_key}' was added to the draft for '{product_key}'. Publish it from Product Specifications after review."}


@router.post("/admin/api/inquiries/{id}/route-suppliers")
async def route_suppliers(
    id: str,
    data: RouteSuppliersPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id, with_for_update=True)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
        
    mark_scope_metadata(inquiry)
    block_reason = routing_block_reason(inquiry)
    if block_reason:
        raise HTTPException(status_code=409, detail=block_reason)

    supplier_ids = list(dict.fromkeys(data.supplier_ids))
    capabilities_by_supplier = await capability_map_for_suppliers(session, supplier_ids)
        
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    orchestrator = WorkflowOrchestrator()
    code = orchestrator._inquiry_code(inquiry)
    
    source_id = f"admin:route-suppliers:{id}:{hashlib.sha1(','.join(sorted(supplier_ids)).encode()).hexdigest()[:16]}"
    scheduled_followups: list[tuple[str, str]] = []
    push_messages: list[MobilePushMessage] = []
    outbound_index = 0
    for supplier_id in supplier_ids:
        supplier = await session.get(Supplier, supplier_id)
        if not supplier or not supplier.is_active or (supplier.metadata_json or {}).get("verification_status") != "approved":
            raise HTTPException(status_code=422, detail=f"Supplier {supplier_id} is not active and approved")
        if not await orchestrator._supplier_within_radius(session, inquiry, supplier):
            raise HTTPException(
                status_code=422,
                detail=f"{supplier.shop_name} is outside its verified service radius for this inquiry",
            )
        match_result = orchestrator.supplier_matcher.find_matches(
            SupplierMatchInput(
                product_category=(inquiry.metadata_json or {}).get("product_category"),
                product_key=(inquiry.metadata_json or {}).get("product_key"),
                structured_json=inquiry.structured_json or {},
                location=inquiry.location,
                limit=1,
            ),
            [
                SupplierCandidate(
                    supplier_id=supplier.id,
                    shop_name=supplier.shop_name,
                    categories=supplier.categories or [],
                    products=supplier.products or [],
                    product_keys=_supplier_product_keys(supplier),
                    capabilities_by_product=capabilities_by_supplier.get(supplier.id, {}),
                    materials=supplier.materials or [],
                    is_active=supplier.is_active,
                )
            ],
        )
        if not match_result.matches:
            raise HTTPException(
                status_code=422,
                detail=f"{supplier.shop_name} does not match this inquiry's product catalog",
            )
        user = await session.get(User, supplier.user_id)
        if not user or not user.phone:
            raise HTTPException(status_code=422, detail=f"{supplier.shop_name} has no reachable supplier account")

        route_stmt = select(InquirySupplierRoute).where(
            InquirySupplierRoute.inquiry_id == id,
            InquirySupplierRoute.supplier_id == supplier_id
        )
        existing_route = (await session.execute(route_stmt)).scalar_one_or_none()
        
        followup_generation = uuid4().hex
        if existing_route:
            if existing_route.status in {InquirySupplierRouteStatus.replied, InquirySupplierRouteStatus.declined}:
                continue
            route_metadata = dict(existing_route.metadata_json or {})
            route_metadata.pop("provider_message_id", None)
            route_metadata.pop("delivery_status", None)
            route_metadata.pop("latest_delivery_status", None)
            existing_route.status = InquirySupplierRouteStatus.queued
            existing_route.sent_at = None
            existing_route.last_error = None
            existing_route.retry_count = 0
            existing_route.metadata_json = {
                **route_metadata,
                "short_code": code,
                "followup_generation": followup_generation,
            }
            route_record = existing_route
        else:
            route = InquirySupplierRoute(
                inquiry_id=id,
                supplier_id=supplier_id,
                status=InquirySupplierRouteStatus.queued,
                sent_at=None,
                retry_count=0,
                metadata_json={
                    "short_code": code,
                    "followup_generation": followup_generation,
                }
            )
            session.add(route)
            await session.flush()
            route_record = route
        scheduled_followups.append((supplier_id, followup_generation))
            
        details = orchestrator._supplier_inquiry_text(inquiry)
        supplier_body = f"Here are the details for inquiry {code}:\n\n{details}\n\nSelect a quick response option to send your quote:"
        rows = [
            {"id": f"opt_ready_{code}", "title": "We Have (Ready Stock)", "description": "Confirm you have ready stock"},
            {"id": f"opt_eta12_{code}", "title": "We Have (ETA 1-2 Days)", "description": "Can dispatch in 1-2 days"},
            {"id": f"opt_eta35_{code}", "title": "We Have (ETA 3-5 Days)", "description": "Can dispatch in 3-5 days"},
            {"id": f"opt_nostock_{code}", "title": "No Stock", "description": "You don't have this item in stock"},
            {"id": f"opt_reject_{code}", "title": "Reject / Pass", "description": "Decline to quote for this request"},
            {"id": f"opt_custom_{code}", "title": "Custom Text Quote", "description": "Reply with a custom text message"},
        ]
        queue_outbox_message(
            session,
            source_message_id=source_id,
            index=outbound_index,
            to_phone=user.phone,
            kind="interactive_list",
            body=supplier_body,
            payload={
                **interaction_payload(
                    OutboundInteraction(body=supplier_body, rows=[ListRow(**row) for row in rows], list_button_text="Quote Options")
                ),
                "route_id": route_record.id,
            },
        )
        outbound_index += 1
        push_messages.append(
            MobilePushMessage(
                to_phone=user.phone,
                title="New sourcing lead",
                body=f"{code} is ready for your quote.",
                data={"event": "supplier_lead", "persona": "supplier", "inquiry_id": inquiry.id, "route_id": route_record.id},
                event_key=f"supplier-lead:{inquiry.id}:{supplier.id}",
            )
        )

    inquiry.status = InquiryStatus.waiting_for_quotes
    _audit_admin(session, "inquiry_routed_manually", "inquiry", inquiry.id, {"supplier_ids": supplier_ids})
    if not inquiry.expires_at or inquiry.expires_at <= datetime.now(UTC):
        inquiry.expires_at = datetime.now(UTC) + timedelta(minutes=settings.quote_timeout_minutes)
    expiry_delay = max(
        1,
        int((inquiry.expires_at - datetime.now(UTC)).total_seconds() // 60),
    )
    await session.commit()
    from app.cloud.cloud_tasks_service import CloudTasksService
    tasks_service = CloudTasksService()
    for supplier_id, generation in scheduled_followups:
        tasks_service.schedule_supplier_followup(
            inquiry_id=id,
            supplier_id=supplier_id,
            delay_minutes=30,
            generation=generation,
        )
    tasks_service.schedule_inquiry_expiry(id, delay_minutes=expiry_delay)
    await dispatch_mobile_pushes(session, push_messages)
    await deliver_pending_outbox(session, source_id)
    return {"status": "success", "message": f"Routed to {len(supplier_ids)} suppliers."}

@router.post("/admin/api/inquiries/{id}/send-summary")
async def send_summary(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id, with_for_update=True)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    if inquiry.status in TERMINAL_INQUIRY_STATUSES:
        raise HTTPException(status_code=409, detail="This inquiry is already closed")
        
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    orchestrator = WorkflowOrchestrator()
    buyer_phone = await orchestrator._buyer_phone_for_inquiry(session, inquiry)
    if not buyer_phone:
        raise HTTPException(status_code=400, detail="Buyer phone number not found")
        
    outbound_messages = await orchestrator._buyer_quote_outbound_messages(session, inquiry, buyer_phone)
    source_id = f"admin:send-summary:{inquiry.id}"
    if not outbound_messages:
         summary_text = await orchestrator._buyer_quote_summary(session, inquiry)
         queue_outbox_message(
             session,
             source_message_id=source_id,
             index=0,
             to_phone=buyer_phone,
             kind="text",
             body=summary_text,
         )
    else:
         for index, msg in enumerate(outbound_messages):
             if msg.interaction:
                 queue_outbox_message(
                     session,
                     source_message_id=source_id,
                     index=index,
                     to_phone=msg.to_phone,
                     kind=("interactive_list" if msg.interaction.rows else "interactive_buttons"),
                     body=msg.interaction.body,
                     payload=interaction_payload(msg.interaction),
                 )
             else:
                 queue_outbox_message(
                     session,
                     source_message_id=source_id,
                     index=index,
                     to_phone=msg.to_phone,
                     kind="text",
                     body=msg.body,
                 )
                 
    inquiry.status = InquiryStatus.buyer_reviewing
    _audit_admin(session, "quote_summary_sent", "inquiry", inquiry.id)
    await session.commit()
    await deliver_pending_outbox(session, source_id)
    return {"status": "success", "message": "Quote summary sent to buyer."}

@router.post("/admin/api/inquiries/{id}/close")
async def close_inquiry(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id, with_for_update=True)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    inquiry.status = InquiryStatus.closed
    open_routes = (
        await session.execute(
            select(InquirySupplierRoute).where(
                InquirySupplierRoute.inquiry_id == id,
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
    ).scalars().all()
    now = datetime.now(UTC)
    for route in open_routes:
        route.status = InquirySupplierRouteStatus.expired
        route.metadata_json = {**(route.metadata_json or {}), "closed_by_admin_at": now.isoformat()}
    _audit_admin(session, "inquiry_closed", "inquiry", inquiry.id, {"expired_route_count": len(open_routes)})
    await session.commit()
    return {"status": "success"}

@router.post("/admin/api/inquiries/{id}/retry-parsing")
async def retry_parsing(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id, with_for_update=True)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    if inquiry.status in TERMINAL_INQUIRY_STATUSES or inquiry.status not in ROUTABLE_INQUIRY_STATUSES:
        raise HTTPException(status_code=409, detail="Only unrouted inquiries can be parsed again")
        
    buyer = await session.get(Buyer, inquiry.buyer_id)
    user = await session.get(User, buyer.user_id) if buyer else None
    
    extractor = InquiryExtractorAgent()
    lang = user.language if user else "en"
    
    intake_plan = await extractor.build_intake_plan(
        InquiryExtractionInput(raw_message=inquiry.raw_message, language=lang),
        session=session
    )
    
    inquiry.structured_json = intake_plan.extraction.structured_json
    inquiry.metadata_json = {
        **(inquiry.metadata_json or {}),
        "product_category": intake_plan.extraction.product_category,
        "product_key": intake_plan.extraction.product_key,
        "product_name": intake_plan.extraction.product_name,
        "extraction_confidence": intake_plan.extraction.confidence,
        "spec_schema_version": intake_plan.specification.schema_version if intake_plan.specification else None,
        "spec_schema_snapshot": intake_plan.specification.snapshot() if intake_plan.specification else None,
    }
    mark_scope_metadata(inquiry)
    
    if intake_plan.missing_spec_plan:
        inquiry.missing_fields = intake_plan.missing_spec_plan.missing_fields
        if intake_plan.ready_to_route:
            inquiry.status = InquiryStatus.ready_to_route
        else:
            inquiry.status = InquiryStatus.missing_specs
    else:
        inquiry.status = InquiryStatus.ready_to_route
    if (inquiry.metadata_json or {}).get("scope_status") != "in_scope":
        inquiry.status = InquiryStatus.human_review
    _audit_admin(session, "inquiry_parsing_retried", "inquiry", inquiry.id, {"status": str(inquiry.status)})

    await session.commit()
    return {
        "status": "success",
        "inquiry": {
            "id": inquiry.id,
            "status": inquiry.status,
            "structured_json": inquiry.structured_json,
            "missing_fields": inquiry.missing_fields
        }
    }

@router.get("/admin/api/buyers")
async def get_buyers(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiries_sub = select(Inquiry.buyer_id, func.count(Inquiry.id).label("inquiry_count")).group_by(Inquiry.buyer_id).subquery()
    stmt = select(
        Buyer, User, func.coalesce(inquiries_sub.c.inquiry_count, 0)
    ).join(
        User, User.id == Buyer.user_id
    ).outerjoin(
        inquiries_sub, inquiries_sub.c.buyer_id == Buyer.id
    ).order_by(Buyer.created_at.desc())
    
    results = (await session.execute(stmt)).all()
    
    return [
        {
            "id": b.id,
            "business_name": b.business_name,
            "location": b.location,
            "industry_type": b.industry_type,
            "contact_name": u.name,
            "phone": u.phone,
            "is_active": u.is_active,
            "created_at": b.created_at,
            "inquiries_count": count
        }
        for b, u, count in results
    ]

@router.get("/admin/api/suppliers")
async def get_suppliers(
    category: str | None = None,
    location: str | None = None,
    active: bool | None = None,
    delivery_available: bool | None = None,
    verification_status: str | None = None,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    stmt = (
        select(Supplier, User, SupplierPlace)
        .join(User, User.id == Supplier.user_id)
        .outerjoin(
            SupplierPlace,
            and_(
                SupplierPlace.supplier_id == Supplier.id,
                SupplierPlace.is_primary.is_(True),
            ),
        )
    )
    filters = []
    if category:
        filters.append(Supplier.categories.contains([category]))
    if location:
        filters.append(Supplier.location.ilike(f"%{location}%"))
    if active is not None:
        filters.append(Supplier.is_active == active)
    if delivery_available is not None:
        filters.append(Supplier.delivery_available == delivery_available)
    if verification_status:
        if verification_status == "pending":
            filters.append(
                or_(
                    Supplier.metadata_json["verification_status"].astext.is_(None),
                    Supplier.metadata_json["verification_status"].astext != "approved"
                )
            )
        else:
            filters.append(Supplier.metadata_json["verification_status"].astext == verification_status)
        
    if filters:
        stmt = stmt.where(and_(*filters))
        
    stmt = stmt.order_by(Supplier.shop_name.asc())
    results = (await session.execute(stmt)).all()
    
    return [
        {
            "id": s.id,
            "shop_name": s.shop_name,
            "phone": u.phone,
            "location": s.location,
            "categories": s.categories,
            "products": s.products,
            "product_ids": (s.metadata_json or {}).get("product_ids") or [],
            "product_keys": _supplier_product_keys(s),
            "materials": s.materials,
            "response_score": s.response_score,
            "quote_quality_score": s.quote_quality_score,
            "is_active": s.is_active,
            "delivery_available": s.delivery_available,
            "verification_status": (s.metadata_json or {}).get("verification_status") or "pending",
            "onboarding_status": (s.metadata_json or {}).get("onboarding_status") or (
                "active" if s.is_active else "pending"
            ),
            "business_type": (s.metadata_json or {}).get("business_type"),
            "gps": (s.metadata_json or {}).get("gps"),
            "service_radius_km": (s.metadata_json or {}).get("service_radius_km", 50),
            "can_remove": settings.app_env == "staging",
            "place": supplier_place_dict(place, s),
        }
        for s, u, place in results
    ]


@router.get("/admin/api/supplier-network")
async def get_supplier_network(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    rows = (
        await session.execute(
            select(Supplier, SupplierPlace)
            .outerjoin(
                SupplierPlace,
                and_(
                    SupplierPlace.supplier_id == Supplier.id,
                    SupplierPlace.is_primary.is_(True),
                ),
            )
            .order_by(Supplier.shop_name.asc())
        )
    ).all()
    suppliers = []
    for supplier, stored_place in rows:
        place = supplier_place_dict(stored_place, supplier)
        if not place:
            continue
        metadata = supplier.metadata_json or {}
        suppliers.append(
            {
                "id": supplier.id,
                "shop_name": supplier.shop_name,
                "is_active": supplier.is_active,
                "verification_status": metadata.get("verification_status") or "pending",
                "product_count": len(metadata.get("product_ids") or supplier.products or []),
                "delivery_available": supplier.delivery_available,
                "response_score": supplier.response_score,
                "place": place,
            }
        )
    mapped_ids = {item["id"] for item in suppliers}
    total = len(rows)
    active = sum(1 for item in suppliers if item["is_active"])
    radii = [float(item["place"]["service_radius_km"]) for item in suppliers]
    return {
        "summary": {
            "total_suppliers": total,
            "mapped_suppliers": len(suppliers),
            "unmapped_suppliers": total - len(mapped_ids),
            "active_mapped_suppliers": active,
            "inactive_mapped_suppliers": len(suppliers) - active,
            "average_radius_km": round(sum(radii) / len(radii), 1) if radii else 0,
        },
        "suppliers": suppliers,
        "refreshed_at": datetime.now(UTC).isoformat(),
    }


@router.get("/admin/api/supplier-onboarding/options")
async def get_supplier_onboarding_options(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    specification_rows = (
        await session.execute(
            text(
                "SELECT id, product_key, "
                "COALESCE(to_jsonb(product_specifications)->>'status', 'published') AS status "
                "FROM product_specifications"
            )
        )
    ).mappings()
    from app.services.product_specifications import get_published_templates

    templates = {
        template.product_key: template
        for template in await get_published_templates(session)
    }
    specifications = {
            specification["product_key"]: {
                "id": str(specification["id"]),
                "status": specification["status"],
                "supplier_fields": [
                    {
                        "key": field.key,
                        "label": field.label,
                        "input_type": field.input_type,
                        "unit_type": field.unit_type,
                        "options": field.options,
                    }
                    for field in (
                        templates[specification["product_key"]].fields
                        if specification["product_key"] in templates
                        else []
                    )
                    if field.is_active and field.key != "quantity"
                ],
            }
            for specification in specification_rows
    }
    options = public_onboarding_options(specifications)
    directory = await load_production_testers()
    return {
        **options,
        "environment": settings.app_env,
        "test_numbers": directory.items,
        "test_numbers_available": directory.available,
    }


@router.post("/admin/api/places/resolve-google-maps")
async def resolve_supplier_google_maps_place(
    data: ResolveGoogleMapsPlacePayload,
    authenticated: bool = Depends(check_admin_auth),
):
    try:
        return await resolve_google_maps_place(data.url)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


async def _supplier_phone_routing_state(session: AsyncSession, phone: str) -> str:
    if settings.app_env != "production":
        return "production"
    return await whatsapp_routing_registry.decision_for_phone(session, phone)


async def _assert_supplier_phone_can_activate(session: AsyncSession, phone: str) -> None:
    routing_state = await _supplier_phone_routing_state(session, phone)
    if routing_state != "production":
        raise HTTPException(
            status_code=409,
            detail=(
                f"This WhatsApp number is {routing_state} in Test Routing. "
                "Save the production supplier as a draft and use Release to production "
                "when staging work is complete."
            ),
        )


async def _assert_staging_tester_identity(phone: str) -> None:
    if settings.app_env != "staging":
        return
    directory = await load_production_testers()
    if not directory.available:
        raise HTTPException(
            status_code=503,
            detail="Production test-number directory is unavailable. Try again before saving.",
        )
    matching = next(
        (item for item in directory.items if item.get("phone_e164") == phone),
        None,
    )
    if not matching or not matching.get("selectable"):
        raise HTTPException(
            status_code=409,
            detail="Choose an active production Test Routing number for a staging supplier.",
        )


def _catalog_metadata(
    product_ids: list[str],
    custom_products: list[str],
) -> dict[str, Any]:
    return {
        "product_ids": list(dict.fromkeys(product_ids)),
        "product_keys": product_keys_from_ids(product_ids),
        "custom_products": list(dict.fromkeys(custom_products)),
    }


def _supplier_product_keys(supplier: Supplier) -> list[str]:
    stored = (supplier.metadata_json or {}).get("product_keys") or []
    if stored:
        return list(dict.fromkeys(str(value) for value in stored if value))
    return catalog_selection_from_values(supplier.products or [])["product_keys"]


def _require_supplier_catalog(supplier: Supplier, action: str) -> None:
    if not supplier.products:
        raise HTTPException(
            status_code=422,
            detail=f"Select at least one fastener product before {action}",
        )


async def _assert_product_schemas_ready(
    session: AsyncSession,
    product_ids: list[str],
) -> None:
    from app.models.product_spec import ProductSpecification

    product_keys = set(product_keys_from_ids(product_ids))
    if not product_keys:
        return
    rows = list(
        (
            await session.execute(
                select(ProductSpecification.product_key).where(
                    ProductSpecification.product_key.in_(product_keys),
                    ProductSpecification.status == "published",
                )
            )
        ).scalars()
    )
    missing = sorted(product_keys - set(rows))
    if missing:
        raise HTTPException(
            status_code=422,
            detail=(
                "Publish the product specification before activating this supplier: "
                + ", ".join(missing)
            ),
        )
@router.post("/admin/api/suppliers/create")
async def create_supplier(
    data: CreateSupplierPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    raw_phone = data.phone
    try:
        phone = normalize_phone(raw_phone, settings.default_country_code)
    except PhoneNormalizationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    await _assert_staging_tester_identity(phone)
    routing_state = await _supplier_phone_routing_state(session, phone)

    try:
        if data.product_ids:
            selected_product_ids = list(dict.fromkeys(data.product_ids))
            selected_products = product_names_from_ids(selected_product_ids)
            inferred_custom_products: list[str] = []
        else:
            legacy_selection = catalog_selection_from_values(data.products)
            selected_product_ids = legacy_selection["product_ids"]
            selected_products = legacy_selection["product_names"]
            inferred_custom_products = legacy_selection["custom_products"]
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    custom_products = list(
        dict.fromkeys(
            [
                *inferred_custom_products,
                *(product.strip() for product in data.custom_products if product.strip()),
            ]
        )
    )
    selected_products = list(dict.fromkeys([*selected_products, *custom_products]))
    unknown_capability_products = set(data.product_capabilities) - set(selected_product_ids)
    if unknown_capability_products:
        raise HTTPException(
            status_code=422,
            detail="Product capabilities must belong to a selected catalog product",
        )
    business_type_ids = {item["id"] for item in BUSINESS_TYPES}
    if data.business_type and data.business_type not in business_type_ids:
        raise HTTPException(status_code=422, detail="Choose a valid supplier business type")
    gstin = data.gstin.strip().upper() if data.gstin else None
    if gstin and (len(gstin) != 15 or not gstin.isalnum()):
        raise HTTPException(status_code=422, detail="Enter a valid 15-character GSTIN")
    place_payload = data.place.model_dump() if data.place else None
    place_gps = (
        {"latitude": data.place.latitude, "longitude": data.place.longitude}
        if data.place
        else None
    )
    gps = _clean_gps(data.gps or place_gps)
    should_activate = data.action == "activate" if data.is_active is None else data.is_active
    if should_activate:
        await _assert_supplier_phone_can_activate(session, phone)
    if should_activate:
        if not data.location or not data.location.strip():
            raise HTTPException(status_code=422, detail="Enter the supplier's primary city before activation")
        if not gps:
            raise HTTPException(status_code=422, detail="Pin the supplier's shop location on the map before activation")
        if not selected_product_ids:
            raise HTTPException(
                status_code=422,
                detail=(
                    "Select at least one catalog fastener linked to a product specification. "
                    "Custom products alone cannot receive automated routing."
                ),
            )

    user_stmt = select(User).where(
        User.phone.in_(phone_lookup_values(phone, settings.default_country_code))
    )
    user = (await session.execute(user_stmt)).scalar_one_or_none()
    
    if not user:
        user = User(
            phone=phone,
            name=data.contact_name or data.shop_name,
            role=UserRole.supplier,
            is_active=should_activate
        )
        session.add(user)
        await session.flush()
    else:
        user.phone = phone
        if user.role == UserRole.buyer:
            raise HTTPException(
                status_code=409,
                detail="This phone belongs to a buyer account. Use a dedicated supplier phone number.",
            )
        if user.role == UserRole.both:
            raise HTTPException(
                status_code=409,
                detail="This legacy dual-role account must be resolved before adding a supplier.",
            )
        elif user.role == UserRole.unknown:
            user.role = UserRole.supplier
        user.is_active = should_activate
            
    supp_stmt = select(Supplier).where(Supplier.user_id == user.id)
    supplier = (await session.execute(supp_stmt)).scalar_one_or_none()
    if supplier:
        raise HTTPException(status_code=409, detail="Supplier profile already exists for this phone number")

    if should_activate:
        await _assert_product_schemas_ready(session, selected_product_ids)

    if gstin:
        gstin_stmt = select(Supplier).where(Supplier.metadata_json["gstin"].astext == gstin)
        if (await session.execute(gstin_stmt)).scalar_one_or_none():
            raise HTTPException(status_code=409, detail="A supplier profile already exists for this GSTIN")

    now = datetime.now(UTC).isoformat()
    metadata_json = {
        "verification_status": "approved" if should_activate else "pending",
        "onboarding_status": (
            "active" if should_activate else "awaiting_release" if routing_state != "production" else "draft"
        ),
        "onboarding_source": "admin",
        "onboarding_version": 3,
        "onboarding_step": 3 if should_activate else data.onboarding_step,
        "business_type": data.business_type,
        "gstin": gstin,
        **_catalog_metadata(selected_product_ids, custom_products),
        "gps": gps,
        "service_radius_km": data.service_radius_km,
        "activated_at": now if should_activate else None,
    }
        
    supplier = Supplier(
        user_id=user.id,
        shop_name=data.shop_name,
        location=data.location,
        categories=["fasteners"] if selected_products else data.categories,
        products=selected_products,
        materials=data.materials,
        minimum_order_qty=data.minimum_order_qty,
        delivery_available=data.delivery_available,
        cities_served=data.cities_served,
        is_active=should_activate,
        notes=data.notes,
        metadata_json=metadata_json,
    )
    # Generate and update vector embedding for supplier
    try:
        from app.cloud.vertex_ai_service import GeminiService
        cats = ", ".join(supplier.categories or [])
        prods = ", ".join(supplier.products or [])
        mats = ", ".join(supplier.materials or [])
        notes = supplier.notes or ""
        text = f"Shop: {supplier.shop_name}. Categories: {cats}. Products: {prods}. Materials: {mats}. Notes: {notes}"
        supplier.embedding = GeminiService().get_embedding(text)
    except Exception:
        logger.exception("admin_failed_to_sync_supplier_embedding")

    session.add(supplier)
    await session.flush()
    if gps:
        try:
            await upsert_primary_supplier_place(
                session,
                supplier,
                place_payload,
                gps,
                data.service_radius_km,
                lookup_existing=False,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
    if selected_product_ids:
        try:
            await replace_supplier_offerings(
                session,
                supplier,
                [
                    {
                        "catalog_product_id": product_id,
                        "capabilities": data.product_capabilities.get(product_id, {}),
                        "is_active": True,
                        "notes": None,
                    }
                    for product_id in selected_product_ids
                ],
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(
        session,
        "supplier.created",
        "supplier",
        supplier.id,
        {
            "action": data.action,
            "products_count": len(selected_products),
            "business_type": data.business_type,
        },
    )
    await session.commit()
    return {
        "status": "success",
        "supplier_id": supplier.id,
        "onboarding_status": metadata_json["onboarding_status"],
    }

@router.get("/admin/api/suppliers/{id}")
async def get_supplier_detail(
    id: UUID,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    result = (await session.execute(
        select(Supplier, User).join(User, User.id == Supplier.user_id).where(Supplier.id == str(id))
    )).one_or_none()
    
    if not result:
        raise HTTPException(status_code=404, detail="Supplier not found")
        
    supplier, user = result
    place = await primary_supplier_place(session, supplier.id)
    offerings = await supplier_offering_details(session, supplier)
    
    # Inquiry history (routes)
    routes_stmt = select(InquirySupplierRoute, Inquiry).join(
        Inquiry, Inquiry.id == InquirySupplierRoute.inquiry_id
    ).where(
        InquirySupplierRoute.supplier_id == str(id)
    ).order_by(InquirySupplierRoute.created_at.desc())
    routes_result = (await session.execute(routes_stmt)).all()
    inquiry_history = [
        {
            "route_id": r.id,
            "inquiry_id": i.id,
            "short_code": (i.metadata_json or {}).get("short_code") or f"YQ-{i.id[:6].upper()}",
            "status": r.status,
            "sent_at": r.sent_at,
            "replied_at": r.replied_at,
            "retry_count": r.retry_count,
            "product_name": i.metadata_json.get("product_name") or i.metadata_json.get("product_key") or "hardware item"
        }
        for r, i in routes_result
    ]
    
    # Quote history
    quotes_stmt = (
        select(Quote, Inquiry)
        .join(Inquiry, Inquiry.id == Quote.inquiry_id)
        .where(Quote.supplier_id == str(id), Quote.is_current.is_(True))
        .order_by(Quote.created_at.desc())
    )
    quotes_result = (await session.execute(quotes_stmt)).all()
    quote_history = [
        {
            "quote_id": q.id,
            "inquiry_id": i.id,
            "short_code": (i.metadata_json or {}).get("short_code") or f"YQ-{i.id[:6].upper()}",
            "raw_reply": q.raw_reply,
            "price": float(q.price) if q.price is not None else None,
            "currency": q.currency,
            "unit": q.unit,
            "availability": q.availability,
            "delivery_time": q.delivery_time,
            "created_at": q.created_at
        }
        for q, i in quotes_result
    ]
    
    return {
        "supplier": {
            "id": supplier.id,
            "shop_name": supplier.shop_name,
            "contact_name": user.name,
            "phone": user.phone,
            "location": supplier.location,
            "categories": supplier.categories,
            "products": supplier.products,
            "product_ids": (supplier.metadata_json or {}).get("product_ids") or [],
            "product_keys": _supplier_product_keys(supplier),
            "materials": supplier.materials,
            "minimum_order_qty": supplier.minimum_order_qty,
            "delivery_available": supplier.delivery_available,
            "cities_served": supplier.cities_served,
            "response_score": supplier.response_score,
            "quote_quality_score": supplier.quote_quality_score,
            "is_active": supplier.is_active,
            "notes": supplier.notes,
            "metadata_json": supplier.metadata_json,
            "place": supplier_place_dict(place, supplier),
        },
        "offerings": offerings,
        "inquiry_history": inquiry_history,
        "quote_history": quote_history
    }

@router.post("/admin/api/suppliers/{id}/update")
async def update_supplier(
    id: UUID,
    data: UpdateSupplierPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    supplier = await session.get(Supplier, str(id))
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
        
    user = await session.get(User, supplier.user_id)
    updates = data.model_dump(exclude_unset=True)
    action = updates.pop("action", None)
    onboarding_step = updates.pop("onboarding_step", None)
    business_type_update = updates.pop("business_type", None) if "business_type" in updates else None
    gstin_update = updates.pop("gstin", None) if "gstin" in updates else None
    product_capabilities_update = (
        updates.pop("product_capabilities", None)
        if "product_capabilities" in updates
        else None
    )
    if action == "activate":
        updates["is_active"] = True
    elif action == "save_draft" and not supplier.is_active:
        updates["is_active"] = False
    if updates.get("is_active") is True:
        if not user:
            raise HTTPException(status_code=409, detail="Supplier user identity is missing")
        await _assert_supplier_phone_can_activate(session, user.phone_e164)
    gps_update = updates.pop("gps", None) if "gps" in updates else None
    radius_update = updates.pop("service_radius_km", None) if "service_radius_km" in updates else None
    place_update = updates.pop("place", None) if "place" in updates else None
    product_ids_update = updates.pop("product_ids", None) if "product_ids" in updates else None
    custom_products_update = updates.pop("custom_products", None) if "custom_products" in updates else None
    if product_capabilities_update is not None and product_ids_update is None:
        raise HTTPException(status_code=422, detail="Product capabilities require the selected product list")
    if product_ids_update is not None:
        try:
            canonical_products = product_names_from_ids(product_ids_update)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        custom_products = list(
            dict.fromkeys(
                product.strip()
                for product in (custom_products_update or [])
                if product.strip()
            )
        )
        supplier.products = [*canonical_products, *custom_products]
        supplier.metadata_json = {
            **(supplier.metadata_json or {}),
            **_catalog_metadata(product_ids_update, custom_products),
            "onboarding_version": 3,
        }
        updates.pop("products", None)
    elif updates.get("products") is not None:
        legacy_selection = catalog_selection_from_values(updates["products"])
        product_ids_update = legacy_selection["product_ids"]
        supplier.products = [
            *legacy_selection["product_names"],
            *legacy_selection["custom_products"],
        ]
        supplier.metadata_json = {
            **(supplier.metadata_json or {}),
            **_catalog_metadata(
                legacy_selection["product_ids"],
                legacy_selection["custom_products"],
            ),
            "onboarding_version": 3,
        }
        updates.pop("products", None)
    metadata = {**(supplier.metadata_json or {})}
    if business_type_update is not None:
        business_type_ids = {item["id"] for item in BUSINESS_TYPES}
        if business_type_update and business_type_update not in business_type_ids:
            raise HTTPException(status_code=422, detail="Choose a valid supplier business type")
        metadata["business_type"] = business_type_update or None
    if gstin_update is not None:
        normalized_gstin = gstin_update.strip().upper() if gstin_update else None
        if normalized_gstin and (len(normalized_gstin) != 15 or not normalized_gstin.isalnum()):
            raise HTTPException(status_code=422, detail="Enter a valid 15-character GSTIN")
        if normalized_gstin:
            duplicate = (
                await session.execute(
                    select(Supplier).where(
                        Supplier.id != supplier.id,
                        Supplier.metadata_json["gstin"].astext == normalized_gstin,
                    )
                )
            ).scalar_one_or_none()
            if duplicate:
                raise HTTPException(status_code=409, detail="A supplier profile already exists for this GSTIN")
        metadata["gstin"] = normalized_gstin
    if onboarding_step is not None:
        metadata["onboarding_step"] = onboarding_step
    if action == "activate":
        metadata.update(
            {
                "verification_status": "approved",
                "onboarding_status": "active",
                "onboarding_step": 3,
                "activated_at": metadata.get("activated_at") or datetime.now(UTC).isoformat(),
            }
        )
    elif action == "save_draft" and not supplier.is_active:
        metadata["verification_status"] = "pending"
        if metadata.get("onboarding_status") != "awaiting_release":
            metadata["onboarding_status"] = "draft"
    supplier.metadata_json = metadata
    if "contact_name" in updates and user:
        user.name = updates["contact_name"]
    if "is_active" in updates:
        supplier.is_active = updates["is_active"]
        if user:
            user.is_active = updates["is_active"]
        stored_place = await primary_supplier_place(session, supplier.id)
        if stored_place:
            stored_place.is_active = updates["is_active"]
            
    if updates.get("shop_name") is not None:
        supplier.shop_name = updates["shop_name"]
    if "location" in updates:
        supplier.location = updates["location"]
    if updates.get("categories") is not None:
        supplier.categories = updates["categories"]
    if updates.get("materials") is not None:
        supplier.materials = updates["materials"]
    if "minimum_order_qty" in updates:
        supplier.minimum_order_qty = updates["minimum_order_qty"]
    if updates.get("delivery_available") is not None:
        supplier.delivery_available = updates["delivery_available"]
    if updates.get("cities_served") is not None:
        supplier.cities_served = updates["cities_served"]
    if "notes" in updates:
        supplier.notes = updates["notes"]
    if updates.get("response_score") is not None:
        supplier.response_score = updates["response_score"]
    if updates.get("quote_quality_score") is not None:
        supplier.quote_quality_score = updates["quote_quality_score"]

    if gps_update is not None:
        cleaned_gps = _clean_gps(gps_update)
        if not cleaned_gps:
            raise HTTPException(status_code=422, detail="Pin a valid supplier shop location on the map")
        supplier.metadata_json = {**(supplier.metadata_json or {}), "gps": cleaned_gps}
    if radius_update is not None:
        supplier.metadata_json = {**(supplier.metadata_json or {}), "service_radius_km": radius_update}
    if gps_update is not None or radius_update is not None or place_update is not None:
        current_gps = _clean_gps((supplier.metadata_json or {}).get("gps"))
        if not current_gps:
            raise HTTPException(status_code=422, detail="Pin a valid supplier shop location on the map")
        current_radius = float((supplier.metadata_json or {}).get("service_radius_km") or 50)
        try:
            await upsert_primary_supplier_place(
                session,
                supplier,
                place_update,
                current_gps,
                current_radius,
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
    if updates.get("is_active") is True:
        if not supplier.location or not supplier.location.strip():
            raise HTTPException(status_code=422, detail="Enter the supplier's primary city before activation")
        if not _clean_gps((supplier.metadata_json or {}).get("gps")):
            raise HTTPException(status_code=422, detail="Pin the supplier's shop location on the map before activation")
        _require_supplier_catalog(supplier, "activation")
    if supplier.is_active and product_ids_update is not None:
        await _assert_product_schemas_ready(session, product_ids_update)
        
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(supplier, "categories")
    flag_modified(supplier, "products")
    flag_modified(supplier, "materials")
    flag_modified(supplier, "cities_served")
    flag_modified(supplier, "metadata_json")
    if product_ids_update is not None:
        try:
            if product_capabilities_update is None:
                await sync_supplier_offerings(session, supplier, product_ids_update)
            else:
                unknown_products = set(product_capabilities_update) - set(product_ids_update)
                if unknown_products:
                    raise ValueError("Product capabilities must belong to a selected catalog product")
                await replace_supplier_offerings(
                    session,
                    supplier,
                    [
                        {
                            "catalog_product_id": product_id,
                            "capabilities": product_capabilities_update.get(product_id, {}),
                            "is_active": True,
                            "notes": None,
                        }
                        for product_id in product_ids_update
                    ],
                )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
    
    # Generate and update vector embedding for supplier
    try:
        from app.cloud.vertex_ai_service import GeminiService
        cats = ", ".join(supplier.categories or [])
        prods = ", ".join(supplier.products or [])
        mats = ", ".join(supplier.materials or [])
        notes = supplier.notes or ""
        text = f"Shop: {supplier.shop_name}. Categories: {cats}. Products: {prods}. Materials: {mats}. Notes: {notes}"
        supplier.embedding = GeminiService().get_embedding(text)
    except Exception:
        logger.exception("admin_failed_to_update_supplier_embedding")

    await session.commit()
    return {"status": "success"}

@router.put("/admin/api/suppliers/{id}/offerings")
async def update_supplier_product_offerings(
    id: UUID,
    data: ReplaceSupplierProductOfferingsPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    supplier = await session.get(Supplier, str(id), with_for_update=True)
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
    try:
        await replace_supplier_offerings(
            session,
            supplier,
            [item.model_dump() for item in data.offerings],
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    _require_supplier_catalog(supplier, "saving product capabilities")
    _audit_admin(
        session,
        "supplier.product_offerings_updated",
        "supplier",
        supplier.id,
        {"offering_count": len(data.offerings)},
    )
    await session.commit()
    return {
        "status": "success",
        "offerings": await supplier_offering_details(session, supplier),
    }


@router.post("/admin/api/suppliers/{id}/deactivate")
async def deactivate_supplier(
    id: UUID,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    supplier = await session.get(Supplier, str(id))
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
    supplier.is_active = False
    supplier.metadata_json = {
        **(supplier.metadata_json or {}),
        "onboarding_status": "paused",
    }
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(supplier, "metadata_json")
    user = await session.get(User, supplier.user_id)
    if user:
        user.is_active = False
        await session.execute(
            update(OutboundMessageOutbox)
            .where(
                OutboundMessageOutbox.to_phone == user.phone,
                OutboundMessageOutbox.status == OutboxStatus.pending,
            )
            .values(
                status=OutboxStatus.failed,
                last_error="Cancelled because the supplier was deactivated",
            )
        )
    _audit_admin(session, "supplier.paused", "supplier", supplier.id)
    await session.commit()
    return {"status": "success"}


@router.delete("/admin/api/suppliers/{id}")
async def remove_test_supplier(
    id: UUID,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    if settings.app_env != "staging":
        raise HTTPException(
            status_code=403,
            detail="Supplier removal is available only in the staging admin.",
        )

    supplier = await session.get(Supplier, str(id))
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
    user = await session.get(User, supplier.user_id)
    supplier_name = supplier.shop_name
    supplier_id = supplier.id
    phone = user.phone if user else None

    quote_ids = select(Quote.id).where(Quote.supplier_id == supplier_id)
    await session.execute(
        update(MessageLog)
        .where(MessageLog.quote_id.in_(quote_ids))
        .values(quote_id=None)
    )
    await session.execute(
        delete(SupplierCreditTransaction).where(
            SupplierCreditTransaction.supplier_id == supplier_id
        )
    )
    await session.execute(
        delete(SupplierPaymentTransaction).where(
            SupplierPaymentTransaction.supplier_id == supplier_id
        )
    )
    await session.execute(delete(Quote).where(Quote.supplier_id == supplier_id))
    await session.execute(
        delete(InquirySupplierRoute).where(
            InquirySupplierRoute.supplier_id == supplier_id
        )
    )
    await session.execute(delete(Supplier).where(Supplier.id == supplier_id))

    if user:
        user.is_active = False
        conversation = (
            await session.execute(
                select(ConversationState).where(ConversationState.user_id == user.id)
            )
        ).scalar_one_or_none()
        if conversation:
            conversation.active_inquiry_id = None
            conversation.current_state = "registered"
            conversation.last_intent = None
            conversation.metadata_json = {}
        await session.execute(
            update(OutboundMessageOutbox)
            .where(
                OutboundMessageOutbox.to_phone == user.phone,
                OutboundMessageOutbox.status == OutboxStatus.pending,
            )
            .values(
                status=OutboxStatus.failed,
                last_error="Cancelled because the staging supplier was removed",
            )
        )

    _audit_admin(
        session,
        "supplier.removed",
        "supplier",
        supplier_id,
        {"shop_name": supplier_name, "phone": phone, "environment": settings.app_env},
    )
    await session.commit()
    return {
        "status": "success",
        "supplier_id": supplier_id,
        "requires_onboarding": True,
    }

@router.post("/admin/api/suppliers/{id}/activate")
async def activate_supplier(
    id: UUID,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    supplier = await session.get(Supplier, str(id))
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
    user = await session.get(User, supplier.user_id)
    if not user:
        raise HTTPException(status_code=409, detail="Supplier user identity is missing")
    await _assert_supplier_phone_can_activate(session, user.phone_e164)
    if not supplier.location or not supplier.location.strip():
        raise HTTPException(status_code=422, detail="Enter the supplier's primary city before activation")
    if not _clean_gps((supplier.metadata_json or {}).get("gps")):
        raise HTTPException(status_code=422, detail="Pin the supplier's shop location on the map before activation")
    _require_supplier_catalog(supplier, "activation")
    supplier.is_active = True
    supplier.metadata_json = {
        **(supplier.metadata_json or {}),
        "verification_status": "approved",
        "onboarding_status": "active",
        "activated_at": datetime.now(UTC).isoformat(),
    }
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(supplier, "metadata_json")
    user.is_active = True
    await _enqueue_outbound_message(
        "app.workers.tasks.send_buyer_message",
        user.phone,
        "Your Yaar supplier account has been activated! You will begin receiving new sourcing inquiries on WhatsApp."
    )
    _audit_admin(session, "supplier.activated", "supplier", supplier.id)
    await session.commit()
    return {"status": "success"}

@router.post("/admin/api/suppliers/{id}/approve")
async def approve_supplier(
    id: UUID,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    supplier = await session.get(Supplier, str(id))
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
    user = await session.get(User, supplier.user_id)
    if not user:
        raise HTTPException(status_code=409, detail="Supplier user identity is missing")
    await _assert_supplier_phone_can_activate(session, user.phone_e164)
    if not supplier.location or not supplier.location.strip():
        raise HTTPException(status_code=422, detail="Enter the supplier's primary city before approval")
    if not _clean_gps((supplier.metadata_json or {}).get("gps")):
        raise HTTPException(status_code=422, detail="Pin the supplier's shop location on the map before approval")
    _require_supplier_catalog(supplier, "approval")
        
    supplier.is_active = True
    supplier.metadata_json = {
        **(supplier.metadata_json or {}),
        "verification_status": "approved",
        "onboarding_status": "active",
        "activated_at": datetime.now(UTC).isoformat(),
    }
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(supplier, "metadata_json")
    
    user.is_active = True
    if user.role == UserRole.unknown:
        user.role = UserRole.supplier
    await _enqueue_outbound_message(
        "app.workers.tasks.send_buyer_message",
        user.phone,
        (
            "Your Yaar supplier profile is approved and active.\n\n"
            f"Starting credit balance: {supplier.credit_balance if supplier.credit_balance is not None else 0}\n\n"
            "Type inbox to view open sourcing requests, or type status to review your supplier status."
        )
    )
    _audit_admin(session, "supplier.approved", "supplier", supplier.id)
    await session.commit()
    return {"status": "success"}

@router.get("/admin/api/quotes")
async def get_quotes(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    stmt = (
        select(Quote, Supplier, Inquiry)
        .join(Supplier, Supplier.id == Quote.supplier_id)
        .join(Inquiry, Inquiry.id == Quote.inquiry_id)
        .where(Quote.is_current.is_(True))
        .order_by(Quote.created_at.desc())
    )
    results = (await session.execute(stmt)).all()
    
    return [
        {
            "id": q.id,
            "inquiry_id": i.id,
            "short_code": (i.metadata_json or {}).get("short_code") or f"YQ-{i.id[:6].upper()}",
            "supplier_id": s.id,
            "supplier_name": s.shop_name,
            "raw_reply": q.raw_reply,
            "price": float(q.price) if q.price is not None else None,
            "currency": q.currency,
            "unit": q.unit,
            "availability": q.availability,
            "delivery_time": q.delivery_time,
            "created_at": q.created_at,
            "parse_status": q.structured_json.get("response_type") or "valid"
        }
        for q, s, i in results
    ]

@router.post("/admin/api/quotes/{id}/update")
async def update_quote(
    id: str,
    data: UpdateQuotePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    quote = await session.get(Quote, id)
    if not quote:
        raise HTTPException(status_code=404, detail="Quote not found")

    inquiry = await session.get(Inquiry, quote.inquiry_id, with_for_update=True)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    if inquiry.status in TERMINAL_INQUIRY_STATUSES:
        raise HTTPException(status_code=409, detail="A quote cannot be edited after the inquiry is complete")

    changes = data.model_dump(exclude_unset=True)
    if not changes:
        raise HTTPException(status_code=422, detail="Provide at least one quote field to update")
    if "price" in changes:
        quote.price = changes["price"]
    if "availability" in changes:
        quote.availability = changes["availability"]
    if "delivery_time" in changes:
        quote.delivery_time = changes["delivery_time"]
    if "notes" in changes:
        quote.notes = changes["notes"]
    if "parse_status" in changes:
        quote.structured_json = {**(quote.structured_json or {}), "response_type": changes["parse_status"]}
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(quote, "structured_json")

    _audit_admin(session, "quote_updated", "quote", quote.id, {"fields": sorted(changes)})
    await session.commit()
    return {"status": "success"}

@router.post("/admin/api/quotes/{id}/ask-clarification")
async def ask_quote_clarification(
    id: str,
    data: QuoteClarificationPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    quote = await session.get(Quote, id)
    if not quote:
        raise HTTPException(status_code=404, detail="Quote not found")

    inquiry = await session.get(Inquiry, quote.inquiry_id, with_for_update=True)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    if inquiry.status in TERMINAL_INQUIRY_STATUSES:
        raise HTTPException(status_code=409, detail="Clarification cannot be requested after the inquiry is complete")
        
    supplier = await session.get(Supplier, quote.supplier_id)
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
        
    user = await session.get(User, supplier.user_id)
    if not user or not user.phone:
        raise HTTPException(status_code=400, detail="Supplier phone number not found")
        
    message = data.message.strip()
    source_message_id = f"admin-quote-clarification:{quote.id}:{uuid4()}"
    queue_outbox_message(
        session,
        source_message_id=source_message_id,
        index=0,
        to_phone=user.phone,
        kind="text",
        body=message,
    )

    quote.structured_json = {
        **(quote.structured_json or {}),
        "needs_clarification": True,
        "clarification_message": message,
    }
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(quote, "structured_json")

    inquiry.status = InquiryStatus.quote_incomplete
    _audit_admin(session, "quote_clarification_requested", "quote", quote.id, {"inquiry_id": inquiry.id})
    await session.commit()
    try:
        await deliver_pending_outbox(session, source_message_id)
    except Exception:
        logger.exception("admin_quote_clarification_delivery_failed", quote_id=quote.id)
    return {"status": "success", "message": "Clarification request sent to supplier."}

@router.get("/admin/api/messages")
async def get_messages(
    direction: str | None = None,
    phone: str | None = None,
    processed: bool | None = None,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    stmt = select(MessageLog)
    filters = []
    if direction:
        filters.append(MessageLog.direction == direction)
    if phone:
        filters.append(MessageLog.phone.like(f"%{phone}%"))
    if processed is not None:
        filters.append(MessageLog.processed == processed)
        
    if filters:
        stmt = stmt.where(and_(*filters))
        
    stmt = stmt.order_by(MessageLog.created_at.desc()).limit(200)
    results = (await session.execute(stmt)).scalars().all()
    
    return [
        {
            "id": m.id,
            "whatsapp_message_id": m.whatsapp_message_id,
            "phone": m.phone,
            "direction": m.direction,
            "role": m.role,
            "message_type": m.message_type,
            "raw_payload": m.raw_payload,
            "text": m.text,
            "processed": m.processed,
            "provider_status": m.provider_status,
            "inquiry_id": m.inquiry_id,
            "created_at": m.created_at
        }
        for m in results
    ]


@router.get("/admin/api/support-requests")
async def get_support_requests(
    processed: bool | None = None,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    stmt = select(SupportRequest)
    if processed is not None:
        if processed:
            stmt = stmt.where(SupportRequest.status == SupportRequestStatus.resolved)
        else:
            stmt = stmt.where(SupportRequest.status != SupportRequestStatus.resolved)
    requests = (
        await session.execute(stmt.order_by(SupportRequest.created_at.desc()).limit(200))
    ).scalars().all()
    request_ids = [item.id for item in requests]
    messages = (
        await session.execute(
            select(SupportMessage)
            .where(SupportMessage.support_request_id.in_(request_ids))
            .order_by(SupportMessage.created_at.asc())
        )
    ).scalars().all() if request_ids else []
    messages_by_request: dict[str, list[dict]] = defaultdict(list)
    for message in messages:
        messages_by_request[message.support_request_id].append(
            {
                "id": message.id,
                "sender": str(message.sender),
                "message": message.message,
                "created_at": message.created_at,
            }
        )
    return [
        {
            "id": item.id,
            "phone": item.phone,
            "role": item.role,
            "message": item.message,
            "category": item.category,
            "channel": item.channel,
            "status": item.status,
            "processed": item.status == SupportRequestStatus.resolved,
            "admin_response": item.admin_response,
            "assigned_to": item.assigned_to,
            "responded_at": item.responded_at,
            "resolved_at": item.resolved_at,
            "user_id": item.user_id,
            "created_at": item.created_at,
            "messages": messages_by_request.get(item.id, []),
        }
        for item in requests
    ]


@router.post("/admin/api/support-requests/{request_id}/respond")
async def respond_to_support_request(
    request_id: str,
    payload: SupportResponsePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    support_request = await session.get(SupportRequest, request_id, with_for_update=True)
    if not support_request:
        raise HTTPException(status_code=404, detail="Support request not found")
    now = datetime.now(UTC)
    support_request.admin_response = payload.response.strip()
    support_request.assigned_to = payload.assigned_to
    support_request.responded_at = now
    support_request.status = (
        SupportRequestStatus.resolved
        if payload.resolve
        else SupportRequestStatus.waiting_for_user
    )
    support_request.resolved_at = now if payload.resolve else None
    session.add(
        SupportMessage(
            support_request_id=support_request.id,
            sender=SupportMessageSender.admin,
            message=payload.response.strip(),
        )
    )
    _audit_admin(session, "support_request_responded", "support_request", support_request.id, {"resolved": payload.resolve})
    await session.commit()
    await dispatch_mobile_pushes(
        session,
        [
            MobilePushMessage(
                to_phone=support_request.phone,
                title="Yaar support replied",
                body=payload.response.strip()[:180],
                data={"event": "support_response", "persona": support_request.role, "support_request_id": support_request.id},
                event_key=f"support-response:{support_request.id}:{int(now.timestamp())}",
            )
        ],
    )
    return {"status": "success", "id": support_request.id, "request_status": support_request.status}


@router.post("/admin/api/support-requests/{request_id}/resolve")
async def resolve_support_request(
    request_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    support_request = await session.get(SupportRequest, request_id, with_for_update=True)
    if not support_request:
        raise HTTPException(status_code=404, detail="Support request not found")
    support_request.status = SupportRequestStatus.resolved
    support_request.resolved_at = datetime.now(UTC)
    _audit_admin(session, "support_request_resolved", "support_request", support_request.id)
    await session.commit()
    return {"status": "success", "id": support_request.id, "processed": True}

@router.get("/admin/api/human-review")
async def get_human_review(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    stmt = select(Inquiry, Buyer, User).join(Buyer, Buyer.id == Inquiry.buyer_id).join(User, User.id == Buyer.user_id).where(
        Inquiry.status == InquiryStatus.human_review
    ).order_by(Inquiry.created_at.desc())
    results = (await session.execute(stmt)).all()
    
    return [
        {
            "id": i.id,
            "short_code": (i.metadata_json or {}).get("short_code") or f"YQ-{i.id[:6].upper()}",
            "buyer_name": u.name or b.business_name,
            "buyer_phone": u.phone,
            "raw_message": i.raw_message,
            "structured_json": i.structured_json,
            "missing_fields": i.missing_fields,
            "reason": (i.metadata_json or {}).get("review_reason") or "AI parsing low confidence or routing failed",
            "created_at": i.created_at
        }
        for i, b, u in results
    ]

@router.post("/admin/api/buyers/{id}/deactivate")
async def deactivate_buyer(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    buyer = await session.get(Buyer, id)
    if not buyer:
        raise HTTPException(status_code=404, detail="Buyer not found")
    user = await session.get(User, buyer.user_id)
    if user:
        user.is_active = False
        await _enqueue_outbound_message(
            "app.workers.tasks.send_buyer_message",
            user.phone,
            "Your Yaar buyer account has been deactivated. You will no longer be able to submit sourcing inquiries on WhatsApp."
        )
    await session.commit()
    return {"status": "success"}

@router.post("/admin/api/buyers/{id}/activate")
async def activate_buyer(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    buyer = await session.get(Buyer, id)
    if not buyer:
        raise HTTPException(status_code=404, detail="Buyer not found")
    user = await session.get(User, buyer.user_id)
    if user:
        user.is_active = True
        await _enqueue_outbound_message(
            "app.workers.tasks.send_buyer_message",
            user.phone,
            "Your Yaar buyer account has been activated! You can now submit new sourcing inquiries on WhatsApp."
        )
    await session.commit()
    return {"status": "success"}


async def _upsert_whatsapp_routing_rule(
    session: AsyncSession,
    *,
    country_code: str,
    national_number: str,
    label: str | None,
    notes: str | None,
    expires_at: datetime | None,
) -> tuple[WhatsAppRoutingRule, bool]:
    country_code, national_number, phone_e164 = _routing_phone_parts(country_code, national_number)
    expiry = _validated_expiry(expires_at)
    production_user = (
        await session.execute(
            select(User).where(
                User.phone.in_(phone_lookup_values(phone_e164, settings.default_country_code))
            )
        )
    ).scalar_one_or_none()
    if production_user:
        raise HTTPException(
            status_code=409,
            detail=(
                "This number already has a production identity. Resolve or use a dedicated "
                "test number before routing it to staging."
            ),
        )
    rule = (
        await session.execute(
            select(WhatsAppRoutingRule).where(WhatsAppRoutingRule.phone_e164 == phone_e164)
        )
    ).scalar_one_or_none()
    created = rule is None
    if rule is None:
        rule = WhatsAppRoutingRule(
            country_code=country_code,
            national_number=national_number,
            phone_e164=phone_e164,
            target_environment="staging",
            label=label.strip() if label else None,
            notes=notes.strip() if notes else None,
            enabled=True,
            expires_at=expiry,
            created_by=settings.admin_username,
            updated_by=settings.admin_username,
        )
        session.add(rule)
    else:
        rule.country_code = country_code
        rule.national_number = national_number
        rule.target_environment = "staging"
        rule.label = label.strip() if label else rule.label
        rule.notes = notes.strip() if notes else rule.notes
        rule.enabled = True
        rule.expires_at = expiry
        rule.released_at = None
        rule.released_by = None
        rule.release_notes = None
        rule.status_forward_until = None
        rule.deleted_at = None
        rule.updated_by = settings.admin_username
    await session.flush()
    _audit_admin(
        session,
        "whatsapp_routing_rule_created" if created else "whatsapp_routing_rule_reactivated",
        "whatsapp_routing_rule",
        rule.id,
        {"phone_e164": phone_e164, "target_environment": "staging"},
    )
    return rule, created


@router.get("/admin/api/settings/whatsapp-routing")
async def get_whatsapp_routing_rules(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    rules = (
        await session.execute(
            select(WhatsAppRoutingRule)
            .where(WhatsAppRoutingRule.deleted_at.is_(None))
            .order_by(WhatsAppRoutingRule.enabled.desc(), WhatsAppRoutingRule.updated_at.desc())
        )
    ).scalars().all()
    items = [_routing_rule_dict(rule) for rule in rules]
    return {
        "source_environment": "production",
        "target_environment": "staging",
        "staging_webhook_configured": bool(settings.staging_webhook_url),
        "cache_ttl_seconds": whatsapp_routing_registry.ttl_seconds,
        "active_count": sum(1 for item in items if item["effective"]),
        "quarantined_count": sum(1 for item in items if item["routing_state"] == "quarantined"),
        "expiring_soon_count": sum(1 for item in items if item["expires_soon"]),
        "items": items,
    }


@router.post("/admin/api/settings/whatsapp-routing/numbers", status_code=201)
async def create_whatsapp_routing_rule(
    data: CreateWhatsAppRoutingRulePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    if not data.confirm_staging_identity:
        raise HTTPException(
            status_code=422,
            detail="Confirm that these numbers belong to approved staging test identities",
        )
    rule, created = await _upsert_whatsapp_routing_rule(
        session,
        country_code=data.country_code,
        national_number=data.national_number,
        label=data.label,
        notes=data.notes,
        expires_at=data.expires_at,
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {"status": "created" if created else "reactivated", "rule": _routing_rule_dict(rule)}


@router.post("/admin/api/settings/whatsapp-routing/bulk", status_code=201)
async def bulk_create_whatsapp_routing_rules(
    data: BulkWhatsAppRoutingRulesPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    if not data.confirm_staging_identity:
        raise HTTPException(
            status_code=422,
            detail="Confirm that these numbers belong to approved staging test identities",
        )
    results: list[dict] = []
    seen: set[str] = set()
    for raw_number in data.numbers:
        country_code, national_number, phone_e164 = _routing_phone_parts(data.country_code, raw_number)
        if phone_e164 in seen:
            continue
        seen.add(phone_e164)
        rule, created = await _upsert_whatsapp_routing_rule(
            session,
            country_code=country_code,
            national_number=national_number,
            label=data.label,
            notes=None,
            expires_at=data.expires_at,
        )
        results.append({"status": "created" if created else "reactivated", "rule": _routing_rule_dict(rule)})
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {"count": len(results), "items": results}


@router.patch("/admin/api/settings/whatsapp-routing/numbers/{rule_id}")
async def update_whatsapp_routing_rule(
    rule_id: str,
    data: UpdateWhatsAppRoutingRulePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        raise HTTPException(status_code=409, detail="A released production route cannot be edited")
    before = _routing_rule_dict(rule)
    fields = data.model_fields_set
    if "label" in fields:
        rule.label = data.label.strip() if data.label else None
    if "notes" in fields:
        rule.notes = data.notes.strip() if data.notes else None
    if data.enabled is not None:
        rule.enabled = data.enabled
    if data.clear_expiry:
        rule.expires_at = None
    elif "expires_at" in fields:
        rule.expires_at = _validated_expiry(data.expires_at)
    rule.updated_by = settings.admin_username
    _audit_admin(
        session,
        "whatsapp_routing_rule_updated",
        "whatsapp_routing_rule",
        rule.id,
        {"before": before, "after": _routing_rule_dict(rule)},
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {"status": "success", "rule": _routing_rule_dict(rule)}


@router.delete("/admin/api/settings/whatsapp-routing/numbers/{rule_id}")
async def delete_whatsapp_routing_rule(
    rule_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        raise HTTPException(status_code=409, detail="A released production route cannot be quarantined")
    rule.enabled = False
    rule.updated_by = settings.admin_username
    _audit_admin(
        session,
        "whatsapp_routing_rule_quarantined",
        "whatsapp_routing_rule",
        rule.id,
        {"phone_e164": rule.phone_e164},
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {"status": "quarantined", "id": rule.id}


@router.post("/admin/api/settings/whatsapp-routing/numbers/{rule_id}/release")
async def release_whatsapp_routing_rule(
    rule_id: str,
    data: ReleaseWhatsAppRoutingRulePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    if not data.confirm_no_active_staging_work:
        raise HTTPException(
            status_code=422,
            detail="Confirm that staging has no active inquiries, quotes, or pending messages",
        )
    rule = await session.get(WhatsAppRoutingRule, rule_id)
    if not rule or rule.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Routing number not found")
    if rule.released_at or rule.target_environment == "production":
        return {"status": "already_released", "rule": _routing_rule_dict(rule)}

    user = (
        await session.execute(
            select(User).where(
                User.phone.in_(phone_lookup_values(rule.phone_e164, settings.default_country_code))
            )
        )
    ).scalar_one_or_none()
    if not user or user.role not in {UserRole.supplier, UserRole.both}:
        raise HTTPException(
            status_code=409,
            detail="Create this supplier as a production draft before releasing the number",
        )
    supplier = (
        await session.execute(select(Supplier).where(Supplier.user_id == user.id))
    ).scalar_one_or_none()
    if not supplier:
        raise HTTPException(
            status_code=409,
            detail="Create this supplier as a production draft before releasing the number",
        )
    if not supplier.location or not supplier.location.strip():
        raise HTTPException(status_code=422, detail="Enter the supplier's primary city before release")
    if not _clean_gps((supplier.metadata_json or {}).get("gps")):
        raise HTTPException(status_code=422, detail="Pin the supplier's shop location before release")
    _require_supplier_catalog(supplier, "release")

    now = datetime.now(UTC)
    before = _routing_rule_dict(rule)
    rule.target_environment = "production"
    rule.enabled = False
    rule.released_at = now
    rule.released_by = settings.admin_username
    rule.release_notes = data.notes.strip()
    rule.status_forward_until = now + timedelta(days=7)
    rule.updated_by = settings.admin_username
    user.is_active = True
    supplier.is_active = True
    supplier.metadata_json = {
        **(supplier.metadata_json or {}),
        "verification_status": "approved",
        "onboarding_status": "active",
        "activated_at": now.isoformat(),
        "released_from_staging_at": now.isoformat(),
    }
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(supplier, "metadata_json")
    _audit_admin(
        session,
        "whatsapp_routing_rule_released_to_production",
        "whatsapp_routing_rule",
        rule.id,
        {"before": before, "after": _routing_rule_dict(rule), "supplier_id": supplier.id},
    )
    await session.commit()
    whatsapp_routing_registry.invalidate()
    return {"status": "released", "rule": _routing_rule_dict(rule)}


@router.post("/admin/api/settings/whatsapp-routing/check")
async def check_whatsapp_routing_rule(
    data: CheckWhatsAppRoutingPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    _require_production_routing_environment()
    _country_code, _national_number, phone_e164 = _routing_phone_parts(
        data.country_code,
        data.national_number,
    )
    target = await whatsapp_routing_registry.decision_for_phone(session, phone_e164)
    return {"phone_e164": phone_e164, "target_environment": target}


@router.get("/admin/api/settings/credit-system")
async def get_credit_system_setting(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    from app.models.system_setting import SystemSetting
    result = await session.execute(
        select(SystemSetting).where(SystemSetting.key == "credit_system_enabled")
    )
    setting = result.scalar_one_or_none()
    enabled = True
    if setting is not None:
        enabled = setting.value.lower() == "true"
    return {"enabled": enabled}


@router.post("/admin/api/settings/credit-system")
async def update_credit_system_setting(
    data: dict,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    from app.models.system_setting import SystemSetting
    enabled = data.get("enabled", True)
    
    result = await session.execute(
        select(SystemSetting).where(SystemSetting.key == "credit_system_enabled")
    )
    setting = result.scalar_one_or_none()
    
    if setting is not None:
        setting.value = str(enabled).lower()
    else:
        setting = SystemSetting(key="credit_system_enabled", value=str(enabled).lower())
        session.add(setting)
        
    await session.commit()
    return {"status": "success", "enabled": enabled}


@router.get("/admin/api/credits/transactions")
async def get_credit_transactions(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    from app.models.credit import SupplierCreditTransaction
    from app.models.user import Supplier, User
    from app.models.inquiry import Inquiry

    stmt = (
        select(SupplierCreditTransaction, Supplier, User)
        .join(Supplier, Supplier.id == SupplierCreditTransaction.supplier_id)
        .join(User, User.id == Supplier.user_id)
        .order_by(SupplierCreditTransaction.created_at.desc())
    )
    results = (await session.execute(stmt)).all()

    # Collect inquiry IDs to load inquiries in bulk
    inquiry_ids = set()
    for txn, _, _ in results:
        inq_id = (txn.metadata_json or {}).get("inquiry_id")
        if inq_id:
            inquiry_ids.add(inq_id)

    inquiries = {}
    if inquiry_ids:
        inq_stmt = select(Inquiry).where(Inquiry.id.in_(list(inquiry_ids)))
        inq_results = (await session.execute(inq_stmt)).scalars().all()
        inquiries = {i.id: i for i in inq_results}

    response_data = []
    for txn, supplier, user in results:
        inq_id = (txn.metadata_json or {}).get("inquiry_id")
        inq = inquiries.get(inq_id) if inq_id else None
        
        inquiry_info = None
        if inq:
            inquiry_info = {
                "id": inq.id,
                "short_code": (inq.metadata_json or {}).get("short_code") or f"YQ-{inq.id[:6].upper()}",
                "product_name": (inq.metadata_json or {}).get("product_name") or "hardware item"
            }

        response_data.append({
            "id": txn.id,
            "supplier_id": supplier.id,
            "shop_name": supplier.shop_name,
            "phone": user.phone,
            "transaction_type": txn.transaction_type,
            "amount": txn.amount,
            "balance_after": txn.balance_after,
            "description": txn.description,
            "metadata": txn.metadata_json,
            "created_at": txn.created_at,
            "inquiry": inquiry_info
        })

    return response_data


@router.get("/admin/api/credits/stats")
async def get_credit_stats(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    from app.models.credit import SupplierCreditTransaction, CreditTransactionType
    from app.models.user import Supplier
    from sqlalchemy import func

    # 1. Total purchased credits
    purchased_query = select(func.sum(SupplierCreditTransaction.amount)).where(
        SupplierCreditTransaction.transaction_type == CreditTransactionType.purchase
    )
    total_purchased = (await session.execute(purchased_query)).scalar() or 0

    # 2. Total revenue (INR)
    from app.models.credit import SupplierPaymentTransaction, PaymentStatus
    revenue_query = select(func.sum(SupplierPaymentTransaction.amount)).where(
        SupplierPaymentTransaction.status == PaymentStatus.success
    )
    total_revenue = float((await session.execute(revenue_query)).scalar() or 0.0)

    # 3. Total credits spent (deductions)
    deductions_query = select(func.sum(SupplierCreditTransaction.amount)).where(
        SupplierCreditTransaction.transaction_type == CreditTransactionType.deduction
    )
    total_spent = abs((await session.execute(deductions_query)).scalar() or 0)

    # 4. Total outstanding balance
    balance_query = select(func.sum(Supplier.credit_balance))
    total_balance = (await session.execute(balance_query)).scalar() or 0

    return {
        "total_purchased": int(total_purchased),
        "total_revenue": total_revenue,
        "total_spent": int(total_spent),
        "total_outstanding_balance": int(total_balance)
    }


@router.get("/admin/api/product-specifications/import-template")
async def download_product_specification_import_template(
    authenticated: bool = Depends(check_admin_auth),
):
    content = (
        "category_key,product_key,product_name,product_aliases,field_key,label,question,"
        "requirement_level,input_type,unit_type,options,allow_custom,allow_unknown\n"
        "fasteners,bolts,Bolts,bolt|hex bolt,diameter,Thread diameter,"
        "What thread diameter do you need?,required,single_select,metric_thread,"
        "M6|M8|M10,true,false\n"
    )
    return PlainTextResponse(
        content,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="yaar-fastener-spec-template.csv"'},
    )


@router.post("/admin/api/product-specifications/seed-fasteners")
async def seed_fastener_product_specifications(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import seed_fastener_drafts

    try:
        items = await seed_fastener_drafts(session)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(session, "fastener_spec_drafts_seeded", "product_specification", "catalog", {"count": len(items)})
    await session.commit()
    return {"status": "success", "count": len(items), "items": items}


@router.post("/admin/api/product-specifications/resources")
async def upload_product_specification_resource(
    file: UploadFile = File(...),
    product_specification_id: str | None = Form(default=None),
    source_url: str | None = Form(default=None),
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.models.product_spec import ProductSpecification
    from app.services.product_specifications import MAX_RESOURCE_BYTES, store_resource

    if product_specification_id and not await session.get(ProductSpecification, product_specification_id):
        raise HTTPException(status_code=404, detail="Product specification not found")
    content = await file.read(MAX_RESOURCE_BYTES + 1)
    if len(content) > MAX_RESOURCE_BYTES:
        raise HTTPException(status_code=413, detail="Resource must be 5 MB or smaller")
    try:
        resource = await store_resource(
            session,
            content=content,
            file_name=file.filename or "reference.txt",
            mime_type=file.content_type,
            product_specification_id=product_specification_id,
            source_url=source_url,
        )
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(
        session,
        "product_spec_resource_uploaded",
        "product_specification_resource",
        resource.id,
        {"file_name": resource.file_name, "product_specification_id": product_specification_id},
    )
    await session.commit()
    return {
        "status": "success",
        "resource": {
            "id": resource.id,
            "file_name": resource.file_name,
            "mime_type": resource.mime_type,
            "parse_status": resource.parse_status,
            "product_specification_id": resource.product_specification_id,
        },
    }


@router.post("/admin/api/product-specifications/resources/{resource_id}/import")
async def import_structured_product_specification_resource(
    resource_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.models.product_spec import ProductSpecificationResource
    from app.services.product_specifications import save_draft, structured_schemas_from_resource

    resource = await session.get(ProductSpecificationResource, resource_id, with_for_update=True)
    if not resource:
        raise HTTPException(status_code=404, detail="Specification resource not found")
    try:
        schemas = structured_schemas_from_resource(resource)
        if not schemas:
            raise ValueError("The resource does not contain any product specifications")
        items = []
        # A multi-product resource is one operation: never keep the early drafts
        # when a later row is invalid.
        async with session.begin_nested():
            for schema in schemas:
                spec, version = await save_draft(
                    session,
                    category_key=schema.get("category_key") or "fasteners",
                    product_key=schema["product_key"],
                    product_name=schema.get("product_name") or schema.get("label") or schema["product_key"].replace("_", " ").title(),
                    aliases=schema.get("aliases") or [],
                    fields=schema.get("fields") or [],
                    source_summary=f"Draft imported from {resource.file_name or 'external resource'}.",
                )
                if len(schemas) == 1:
                    resource.product_specification_id = spec.id
                    resource.version_id = version.id
                items.append({"id": spec.id, "product_key": spec.product_key, "draft_version": version.version_number})
        resource.parse_status = "draft_created"
        resource.parse_error = None
    except (KeyError, TypeError, ValueError) as error:
        resource.parse_status = "failed"
        resource.parse_error = str(error)[:2000]
        await session.commit()
        raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(session, "product_spec_resource_imported", "product_specification_resource", resource.id, {"draft_count": len(items)})
    await session.commit()
    return {"status": "success", "count": len(items), "items": items}


@router.post("/admin/api/product-specifications/resources/{resource_id}/generate-draft")
async def generate_product_specification_draft_from_resource(
    resource_id: str,
    data: GenerateSpecificationFromResourcePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.agentic.adk_adapter import is_live_agent_enabled, load_google_adk_agent_class, run_adk_agent
    from app.agentic.research_agent import ResearchSpecificationOutput
    from app.models.product_spec import ProductSpecificationResource
    from app.services.product_specifications import save_draft

    resource = await session.get(ProductSpecificationResource, resource_id, with_for_update=True)
    if not resource:
        raise HTTPException(status_code=404, detail="Specification resource not found")
    if not is_live_agent_enabled():
        raise HTTPException(status_code=503, detail="AI draft generation is not enabled in this environment")
    Agent = load_google_adk_agent_class()
    agent = Agent(
        name="yaar_admin_fastener_spec_research",
        model=settings.gemini_model,
        instruction=(
            "Extract a complete fastener purchasing specification schema from the supplied reference. "
            "Do not invent standards or option values absent from the reference. Extract every purchasing field the reference defines. "
            "Every extracted field needs a precise buyer-facing question and is required by default; an admin may relax it later. "
            "Quantity must be required. Return only the output schema."
        ),
        output_schema=ResearchSpecificationOutput,
    )
    try:
        result = await run_adk_agent(
            agent,
            f"Product: {data.product_name} ({data.product_key})\n\nReference:\n{resource.extracted_text[:50_000]}",
        )
    except Exception as error:
        resource.parse_status = "failed"
        resource.parse_error = f"AI draft generation failed: {error}"[:2000]
        await session.commit()
        raise HTTPException(status_code=502, detail="AI draft generation failed; the reference remains available for review") from error
    if not result:
        resource.parse_status = "failed"
        resource.parse_error = "The AI returned no specification schema"
        await session.commit()
        raise HTTPException(status_code=422, detail="The AI could not derive a specification schema from this resource")
    fields = []
    for index, field in enumerate(result.fields):
        raw = field.model_dump(mode="json")
        raw["requirement_level"] = "required"
        raw["display_order"] = index
        fields.append(raw)
    try:
        spec, version = await save_draft(
            session,
            category_key="fasteners",
            product_key=data.product_key,
            product_name=data.product_name,
            aliases=list(dict.fromkeys([*data.aliases, *(result.aliases or [])])),
            fields=fields,
            source_summary=f"AI-assisted draft from {resource.file_name or 'external reference'}; admin validation required.",
        )
    except ValueError as error:
        resource.parse_status = "failed"
        resource.parse_error = str(error)[:2000]
        await session.commit()
        raise HTTPException(status_code=422, detail=str(error)) from error
    resource.product_specification_id = spec.id
    resource.version_id = version.id
    resource.parse_status = "draft_created"
    resource.parse_error = None
    _audit_admin(session, "product_spec_ai_draft_generated", "product_specification", spec.id, {"resource_id": resource.id})
    await session.commit()
    return {"status": "success", "id": spec.id, "draft_version": version.version_number}


@router.get("/admin/api/product-specifications")
async def get_product_specifications(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import list_specifications

    return await list_specifications(session)


@router.post("/admin/api/product-specifications")
async def create_product_specification_draft(
    data: ProductSpecificationDraftPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import save_draft

    try:
        spec, version = await save_draft(session, **data.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(session, "product_spec_draft_saved", "product_specification", spec.id, {"draft_version": version.version_number})
    await session.commit()
    return {"status": "success", "id": spec.id, "draft_version": version.version_number}


@router.get("/admin/api/product-specifications/{spec_id}")
async def get_product_specification_detail(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import specification_detail

    detail = await specification_detail(session, spec_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Product specification not found")
    return detail


@router.put("/admin/api/product-specifications/{spec_id}/draft")
async def update_product_specification_draft(
    spec_id: str,
    data: ProductSpecificationDraftPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.models.product_spec import ProductSpecification
    from app.services.product_specifications import save_draft

    spec = await session.get(ProductSpecification, spec_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Product specification not found")
    if spec.product_key != data.product_key:
        raise HTTPException(status_code=409, detail="Product key cannot change after creation")
    try:
        spec, version = await save_draft(session, **data.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(session, "product_spec_draft_updated", "product_specification", spec.id, {"draft_version": version.version_number})
    await session.commit()
    return {"status": "success", "id": spec.id, "draft_version": version.version_number}


@router.post("/admin/api/product-specifications/{spec_id}/preview")
async def preview_product_specification(
    spec_id: str,
    data: PreviewSpecificationPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.agentic.spec_templates import ProductSpecCatalog, build_spec_prompt
    from app.models.product_spec import ProductSpecification, ProductSpecificationVersion
    from app.services.product_specifications import version_to_template

    spec = await session.get(ProductSpecification, spec_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Product specification not found")
    target_version = spec.draft_version or spec.published_version
    version = (
        await session.execute(
            select(ProductSpecificationVersion).where(
                ProductSpecificationVersion.product_specification_id == spec.id,
                ProductSpecificationVersion.version_number == target_version,
            )
        )
    ).scalar_one_or_none()
    if not version:
        raise HTTPException(status_code=404, detail="Specification version not found")
    template = await version_to_template(session, spec, version)
    plan = ProductSpecCatalog.from_templates([template]).plan_missing_specs(template, data.answers)
    return {"template": template.model_dump(mode="json"), "plan": plan.model_dump(mode="json"), "prompt": build_spec_prompt(plan)}


@router.post("/admin/api/product-specifications/{spec_id}/publish")
async def publish_product_specification(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import publish_draft

    try:
        template = await publish_draft(session, spec_id)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    _audit_admin(
        session,
        "product_spec_published",
        "product_specification",
        spec_id,
        {"schema_version": template.schema_version, "required_fields": template.required_fields},
    )
    await session.commit()
    return {"status": "success", "template": template.model_dump(mode="json")}


@router.post("/admin/api/product-specifications/{spec_id}/archive")
async def archive_product_specification(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import archive_specification

    try:
        spec = await archive_specification(session, spec_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    _audit_admin(session, "product_spec_archived", "product_specification", spec.id)
    await session.commit()
    return {"status": "success", "product_status": spec.status}


@router.post("/admin/api/product-specifications/{spec_id}/restore")
async def restore_product_specification(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import restore_specification

    try:
        spec = await restore_specification(session, spec_id)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    _audit_admin(session, "product_spec_restored", "product_specification", spec.id)
    await session.commit()
    return {"status": "success", "product_status": spec.status}


@router.delete("/admin/api/product-specifications/{spec_id}")
async def delete_product_specification(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import delete_unused_specification

    try:
        await delete_unused_specification(session, spec_id)
    except ValueError as error:
        message = str(error)
        status_code = 404 if message == "Product specification not found" else 409
        raise HTTPException(status_code=status_code, detail=message) from error
    _audit_admin(session, "product_spec_deleted", "product_specification", spec_id)
    await session.commit()
    return {"status": "success"}

