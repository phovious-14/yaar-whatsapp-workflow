from datetime import datetime, UTC, timezone, timedelta
import asyncio
from collections import defaultdict, deque
import hmac
import hashlib
import json
import secrets
import time
from typing import Any
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, and_, or_, func
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.core.config import settings
from app.core.phone import PhoneNormalizationError, normalize_phone, phone_lookup_values
from app.core.database import get_session
from app.core.queue import outbound_queue
from app.models.user import User, Buyer, Supplier, UserRole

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
from app.agentic.inquiry_extractor import InquiryExtractorAgent, InquiryExtractionInput

router = APIRouter()
logger = structlog.get_logger(__name__)
_login_attempts: dict[str, deque[float]] = defaultdict(deque)
_login_attempts_lock = asyncio.Lock()


class AdminLoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=512)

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
        "total_buyers": total_buyers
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
            "last_error": r.last_error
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
    data: dict,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
        
    if "structured_json" in data:
        inquiry.structured_json = data["structured_json"]
        if "location" in data["structured_json"]:
            inquiry.location = data["structured_json"]["location"]
        if "urgency" in data["structured_json"]:
            inquiry.urgency = data["structured_json"]["urgency"]
            
    if "missing_fields" in data:
        inquiry.missing_fields = data["missing_fields"]
        
    if "status" in data:
        inquiry.status = data["status"]
        
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(inquiry, "structured_json")
    flag_modified(inquiry, "missing_fields")
    
    await session.commit()
    return {"status": "success", "inquiry": {"id": inquiry.id, "status": inquiry.status, "structured_json": inquiry.structured_json}}


@router.post("/admin/api/inquiries/{id}/approve-feedback-spec")
async def approve_feedback_spec(
    id: str,
    data: dict,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
        
    spec_key = data.get("spec_key")
    if not spec_key:
        raise HTTPException(status_code=400, detail="Specification key not provided")
        
    product_key = (inquiry.metadata_json or {}).get("product_key")
    if not product_key:
        raise HTTPException(status_code=400, detail="Product key not found in inquiry metadata")
        
    from app.models.product_spec import ProductSpecification
    stmt = select(ProductSpecification).where(ProductSpecification.product_key == product_key)
    res = await session.execute(stmt)
    row = res.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="Product specification template not found")
        
    required = list(row.required_fields or [])
    optional = list(row.optional_fields or [])
    fields = list(row.fields or [])
    
    if spec_key not in required:
        required.append(spec_key)
        label = spec_key.replace("_", " ").title()
        fields.append({
            "key": spec_key,
            "label": label,
            "question": f"What {label.lower()} do you need?",
            "options": []
        })
        row.required_fields = required
        row.optional_fields = []
        row.fields = fields
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(row, "required_fields")
        flag_modified(row, "optional_fields")
        flag_modified(row, "fields")
        
    inquiry_meta = dict(inquiry.metadata_json or {})
    feedback_specs = inquiry_meta.get("feedback_specs", {})
    if spec_key in feedback_specs or "custom_spec" in feedback_specs or spec_key == "custom_spec":
        inquiry_meta["feedback_approved"] = True
        inquiry_meta["feedback_approved_spec_keys"] = inquiry_meta.get("feedback_approved_spec_keys", []) + [spec_key]
        inquiry.metadata_json = inquiry_meta
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(inquiry, "metadata_json")
        
    await session.commit()
    return {"status": "success", "message": f"Feedback specification '{spec_key}' approved and added to catalog for product '{product_key}'."}


@router.post("/admin/api/inquiries/{id}/route-suppliers")
async def route_suppliers(
    id: str,
    data: dict,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
        
    supplier_ids = data.get("supplier_ids", [])
    if not supplier_ids:
        raise HTTPException(status_code=400, detail="No supplier IDs provided")
        
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    orchestrator = WorkflowOrchestrator()
    code = orchestrator._inquiry_code(inquiry)
    
    for supplier_id in supplier_ids:
        route_stmt = select(InquirySupplierRoute).where(
            InquirySupplierRoute.inquiry_id == id,
            InquirySupplierRoute.supplier_id == supplier_id
        )
        existing_route = (await session.execute(route_stmt)).scalar_one_or_none()
        
        from app.cloud.cloud_tasks_service import CloudTasksService
        tasks_service = CloudTasksService()
        
        followup_generation = uuid4().hex
        if existing_route:
            existing_route.status = InquirySupplierRouteStatus.sent
            existing_route.sent_at = datetime.now(UTC)
            existing_route.retry_count = 0
            existing_route.metadata_json = {
                **(existing_route.metadata_json or {}),
                "short_code": code,
                "followup_generation": followup_generation,
            }
        else:
            route = InquirySupplierRoute(
                inquiry_id=id,
                supplier_id=supplier_id,
                status=InquirySupplierRouteStatus.sent,
                sent_at=datetime.now(UTC),
                retry_count=0,
                metadata_json={
                    "short_code": code,
                    "followup_generation": followup_generation,
                }
            )
            session.add(route)
            
        tasks_service.schedule_supplier_followup(
            inquiry_id=id,
            supplier_id=supplier_id,
            delay_minutes=30,
            generation=followup_generation,
        )
            
        supplier = await session.get(Supplier, supplier_id)
        if supplier:
            user = await session.get(User, supplier.user_id)
            if user and user.phone:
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
                
                await _enqueue_outbound_message(
                    "app.workers.tasks.send_interactive_message",
                    user.phone,
                    supplier_body,
                    [],
                    rows,
                    "Quote Options"
                )
                
    inquiry.status = InquiryStatus.waiting_for_quotes
    if not inquiry.expires_at or inquiry.expires_at <= datetime.now(UTC):
        inquiry.expires_at = datetime.now(UTC) + timedelta(minutes=settings.quote_timeout_minutes)
    expiry_delay = max(
        1,
        int((inquiry.expires_at - datetime.now(UTC)).total_seconds() // 60),
    )
    CloudTasksService().schedule_inquiry_expiry(id, delay_minutes=expiry_delay)
    await session.commit()
    return {"status": "success", "message": f"Routed to {len(supplier_ids)} suppliers."}

@router.post("/admin/api/inquiries/{id}/send-summary")
async def send_summary(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
        
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    orchestrator = WorkflowOrchestrator()
    buyer_phone = await orchestrator._buyer_phone_for_inquiry(session, inquiry)
    if not buyer_phone:
        raise HTTPException(status_code=400, detail="Buyer phone number not found")
        
    outbound_messages = await orchestrator._buyer_quote_outbound_messages(session, inquiry, buyer_phone)
    if not outbound_messages:
         summary_text = await orchestrator._buyer_quote_summary(session, inquiry)
         await _enqueue_outbound_message("app.workers.tasks.send_buyer_message", buyer_phone, summary_text)
    else:
         for msg in outbound_messages:
             if msg.interaction:
                 interaction = msg.interaction
                 await _enqueue_outbound_message(
                     "app.workers.tasks.send_interactive_message",
                     msg.to_phone,
                     interaction.body,
                     [b.__dict__ for b in interaction.buttons or []],
                     [r.__dict__ for r in interaction.rows or []],
                     interaction.list_button_text
                 )
             else:
                 await _enqueue_outbound_message("app.workers.tasks.send_buyer_message", msg.to_phone, msg.body)
                 
    inquiry.status = InquiryStatus.buyer_reviewing
    await session.commit()
    return {"status": "success", "message": "Quote summary sent to buyer."}

@router.post("/admin/api/inquiries/{id}/close")
async def close_inquiry(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
    inquiry.status = InquiryStatus.closed
    await session.commit()
    return {"status": "success"}

@router.post("/admin/api/inquiries/{id}/retry-parsing")
async def retry_parsing(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    inquiry = await session.get(Inquiry, id)
    if not inquiry:
        raise HTTPException(status_code=404, detail="Inquiry not found")
        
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
        "extraction_confidence": intake_plan.extraction.confidence
    }
    
    if intake_plan.missing_spec_plan:
        inquiry.missing_fields = intake_plan.missing_spec_plan.missing_fields
        if intake_plan.ready_to_route:
            inquiry.status = InquiryStatus.ready_to_route
        else:
            inquiry.status = InquiryStatus.missing_specs
    else:
        inquiry.status = InquiryStatus.ready_to_route
        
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
    stmt = select(Supplier, User).join(User, User.id == Supplier.user_id)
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
            "materials": s.materials,
            "response_score": s.response_score,
            "quote_quality_score": s.quote_quality_score,
            "is_active": s.is_active,
            "delivery_available": s.delivery_available,
            "verification_status": (s.metadata_json or {}).get("verification_status") or "pending"
        }
        for s, u in results
    ]

@router.post("/admin/api/suppliers/create")
async def create_supplier(
    data: dict,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    raw_phone = data.get("phone")
    if not raw_phone:
        raise HTTPException(status_code=400, detail="Phone number is required")
    try:
        phone = normalize_phone(raw_phone, settings.default_country_code)
    except PhoneNormalizationError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    user_stmt = select(User).where(
        User.phone.in_(phone_lookup_values(phone, settings.default_country_code))
    )
    user = (await session.execute(user_stmt)).scalar_one_or_none()
    
    if not user:
        user = User(
            phone=phone,
            name=data.get("contact_name") or data.get("shop_name"),
            role=UserRole.supplier,
            is_active=True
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
        user.is_active = True
            
    supp_stmt = select(Supplier).where(Supplier.user_id == user.id)
    supplier = (await session.execute(supp_stmt)).scalar_one_or_none()
    if supplier:
        raise HTTPException(status_code=400, detail="Supplier profile already exists for this phone number")
        
    supplier = Supplier(
        user_id=user.id,
        shop_name=data.get("shop_name"),
        location=data.get("location"),
        categories=data.get("categories") or [],
        products=data.get("products") or [],
        materials=data.get("materials") or [],
        minimum_order_qty=data.get("minimum_order_qty"),
        delivery_available=data.get("delivery_available") or False,
        cities_served=data.get("cities_served") or [],
        is_active=data.get("is_active", True),
        notes=data.get("notes"),
        metadata_json={"verification_status": "approved"}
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
    await session.commit()
    return {"status": "success", "supplier_id": supplier.id}

@router.get("/admin/api/suppliers/{id}")
async def get_supplier_detail(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    result = (await session.execute(
        select(Supplier, User).join(User, User.id == Supplier.user_id).where(Supplier.id == id)
    )).one_or_none()
    
    if not result:
        raise HTTPException(status_code=404, detail="Supplier not found")
        
    supplier, user = result
    
    # Inquiry history (routes)
    routes_stmt = select(InquirySupplierRoute, Inquiry).join(
        Inquiry, Inquiry.id == InquirySupplierRoute.inquiry_id
    ).where(
        InquirySupplierRoute.supplier_id == id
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
        .where(Quote.supplier_id == id, Quote.is_current.is_(True))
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
            "materials": supplier.materials,
            "minimum_order_qty": supplier.minimum_order_qty,
            "delivery_available": supplier.delivery_available,
            "cities_served": supplier.cities_served,
            "response_score": supplier.response_score,
            "quote_quality_score": supplier.quote_quality_score,
            "is_active": supplier.is_active,
            "notes": supplier.notes,
            "metadata_json": supplier.metadata_json
        },
        "inquiry_history": inquiry_history,
        "quote_history": quote_history
    }

@router.post("/admin/api/suppliers/{id}/update")
async def update_supplier(
    id: str,
    data: dict,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    supplier = await session.get(Supplier, id)
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
        
    user = await session.get(User, supplier.user_id)
    if "contact_name" in data and user:
        user.name = data["contact_name"]
    if "is_active" in data:
        supplier.is_active = data["is_active"]
        if user:
            user.is_active = data["is_active"]
            
    if "shop_name" in data:
        supplier.shop_name = data["shop_name"]
    if "location" in data:
        supplier.location = data["location"]
    if "categories" in data:
        supplier.categories = data["categories"]
    if "products" in data:
        supplier.products = data["products"]
    if "materials" in data:
        supplier.materials = data["materials"]
    if "minimum_order_qty" in data:
        supplier.minimum_order_qty = data["minimum_order_qty"]
    if "delivery_available" in data:
        supplier.delivery_available = data["delivery_available"]
    if "cities_served" in data:
        supplier.cities_served = data["cities_served"]
    if "notes" in data:
        supplier.notes = data["notes"]
    if "response_score" in data:
        supplier.response_score = float(data["response_score"])
    if "quote_quality_score" in data:
        supplier.quote_quality_score = float(data["quote_quality_score"])
        
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(supplier, "categories")
    flag_modified(supplier, "products")
    flag_modified(supplier, "materials")
    flag_modified(supplier, "cities_served")
    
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

@router.post("/admin/api/suppliers/{id}/deactivate")
async def deactivate_supplier(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    supplier = await session.get(Supplier, id)
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
    supplier.is_active = False
    user = await session.get(User, supplier.user_id)
    if user:
        user.is_active = False
        await _enqueue_outbound_message(
            "app.workers.tasks.send_buyer_message",
            user.phone,
            "Your Yaar supplier account has been deactivated. You will no longer receive new sourcing inquiries on WhatsApp."
        )
    await session.commit()
    return {"status": "success"}

@router.post("/admin/api/suppliers/{id}/activate")
async def activate_supplier(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    supplier = await session.get(Supplier, id)
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
    supplier.is_active = True
    user = await session.get(User, supplier.user_id)
    if user:
        user.is_active = True
        await _enqueue_outbound_message(
            "app.workers.tasks.send_buyer_message",
            user.phone,
            "Your Yaar supplier account has been activated! You will begin receiving new sourcing inquiries on WhatsApp."
        )
    await session.commit()
    return {"status": "success"}

@router.post("/admin/api/suppliers/{id}/approve")
async def approve_supplier(
    id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    supplier = await session.get(Supplier, id)
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
        
    supplier.is_active = True
    supplier.metadata_json = {
        **(supplier.metadata_json or {}),
        "verification_status": "approved"
    }
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(supplier, "metadata_json")
    
    user = await session.get(User, supplier.user_id)
    if user:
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
    data: dict,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    quote = await session.get(Quote, id)
    if not quote:
        raise HTTPException(status_code=404, detail="Quote not found")
        
    if "price" in data:
        quote.price = data["price"]
    if "availability" in data:
        quote.availability = data["availability"]
    if "delivery_time" in data:
        quote.delivery_time = data["delivery_time"]
    if "notes" in data:
        quote.notes = data["notes"]
    if "parse_status" in data:
        quote.structured_json["response_type"] = data["parse_status"]
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(quote, "structured_json")
        
    await session.commit()
    return {"status": "success"}

@router.post("/admin/api/quotes/{id}/ask-clarification")
async def ask_quote_clarification(
    id: str,
    data: dict,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth)
):
    quote = await session.get(Quote, id)
    if not quote:
        raise HTTPException(status_code=404, detail="Quote not found")
        
    supplier = await session.get(Supplier, quote.supplier_id)
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier not found")
        
    user = await session.get(User, supplier.user_id)
    if not user or not user.phone:
        raise HTTPException(status_code=400, detail="Supplier phone number not found")
        
    message = data.get("message")
    if not message:
        raise HTTPException(status_code=400, detail="Clarification message is required")
        
    await _enqueue_outbound_message("app.workers.tasks.send_buyer_message", user.phone, message)
    
    quote.structured_json["needs_clarification"] = True
    quote.structured_json["clarification_message"] = message
    from sqlalchemy.orm.attributes import flag_modified
    flag_modified(quote, "structured_json")
    
    inquiry = await session.get(Inquiry, quote.inquiry_id)
    if inquiry:
        inquiry.status = InquiryStatus.quote_incomplete
        
    await session.commit()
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
    stmt = select(MessageLog).where(MessageLog.message_type == "support_request")
    if processed is not None:
        stmt = stmt.where(MessageLog.processed == processed)
    requests = (
        await session.execute(stmt.order_by(MessageLog.created_at.desc()).limit(200))
    ).scalars().all()
    return [
        {
            "id": item.id,
            "phone": item.phone,
            "role": item.role,
            "message": item.text,
            "channel": (item.raw_payload or {}).get("channel"),
            "processed": item.processed,
            "user_id": item.user_id,
            "created_at": item.created_at,
        }
        for item in requests
    ]


@router.post("/admin/api/support-requests/{request_id}/resolve")
async def resolve_support_request(
    request_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    support_request = await session.get(MessageLog, request_id)
    if not support_request or support_request.message_type != "support_request":
        raise HTTPException(status_code=404, detail="Support request not found")
    support_request.processed = True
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

