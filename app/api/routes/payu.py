import hashlib
import hmac
from decimal import Decimal, InvalidOperation
from html import escape
import structlog
from fastapi import APIRouter, Depends, Form, Request, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_session
from app.models.credit import (
    SupplierPaymentTransaction,
    SupplierCreditTransaction,
    PaymentStatus,
    CreditTransactionType
)
from app.models.user import Supplier, User
from app.services.outbox import deliver_pending_outbox, queue_outbox_message

logger = structlog.get_logger(__name__)

router = APIRouter()


def _require_payments_enabled() -> None:
    if settings.app_env != "local" and not settings.payu_enabled:
        raise HTTPException(status_code=503, detail="Payments are temporarily unavailable")


@router.get("/checkout", response_class=HTMLResponse)
async def payu_checkout(request: Request, txnid: str, db: AsyncSession = Depends(get_session)):
    _require_payments_enabled()
    stmt = select(SupplierPaymentTransaction).where(SupplierPaymentTransaction.txnid == txnid)
    res = await db.execute(stmt)
    txn = res.scalar_one_or_none()
    if not txn:
        raise HTTPException(status_code=404, detail="Transaction not found")

    supplier = await db.get(Supplier, txn.supplier_id)
    user = await db.get(User, supplier.user_id) if supplier else None

    firstname = user.name or "Supplier" if user else "Supplier"
    email = f"{user.phone or 'supplier'}@yaar.ai" if user else "supplier@yaar.ai"
    phone = user.phone or "" if user else ""

    amount_str = f"{txn.amount:.2f}"
    productinfo = f"{txn.credits} Credits Package"

    # The mock simulator is local-only. Managed environments always fail closed.
    if not settings.payu_merchant_key or not settings.payu_merchant_salt:
        if settings.app_env != "local":
            raise HTTPException(status_code=503, detail="Payment gateway is not configured")
        html = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Yaar Billing Sandbox</title>
            <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;600;800&display=swap" rel="stylesheet">
            <style>
                body {{
                    font-family: 'Outfit', sans-serif;
                    background: linear-gradient(135deg, #0f172a, #1e1b4b);
                    color: #f1f5f9;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    min-height: 100vh;
                    margin: 0;
                }}
                .card {{
                    background: rgba(30, 41, 59, 0.7);
                    backdrop-filter: blur(16px);
                    border: 1px solid rgba(255, 255, 255, 0.1);
                    border-radius: 24px;
                    padding: 40px;
                    max-width: 450px;
                    width: 100%;
                    box-shadow: 0 20px 25px -5px rgba(0, 0, 0, 0.5);
                    text-align: center;
                }}
                h1 {{
                    font-size: 28px;
                    font-weight: 800;
                    background: linear-gradient(to right, #38bdf8, #818cf8);
                    -webkit-background-clip: text;
                    -webkit-text-fill-color: transparent;
                    margin-bottom: 24px;
                }}
                .details {{
                    background: rgba(15, 23, 42, 0.6);
                    border-radius: 16px;
                    padding: 20px;
                    margin-bottom: 30px;
                    text-align: left;
                }}
                .row {{
                    display: flex;
                    justify-content: space-between;
                    margin-bottom: 12px;
                    font-size: 15px;
                }}
                .label {{ color: #94a3b8; }}
                .val {{ color: #e2e8f0; font-weight: 600; }}
                .btn {{
                    display: block;
                    width: 100%;
                    padding: 16px;
                    border-radius: 12px;
                    border: none;
                    font-size: 16px;
                    font-weight: 600;
                    cursor: pointer;
                    margin-bottom: 12px;
                    transition: all 0.2s ease;
                }}
                .btn-success {{
                    background: linear-gradient(to right, #10b981, #059669);
                    color: white;
                }}
                .btn-success:hover {{
                    transform: translateY(-2px);
                    box-shadow: 0 4px 12px rgba(16, 185, 129, 0.4);
                }}
                .btn-fail {{
                    background: rgba(239, 68, 68, 0.1);
                    color: #f87171;
                    border: 1px solid rgba(239, 68, 68, 0.2);
                }}
                .btn-fail:hover {{
                    background: rgba(239, 68, 68, 0.2);
                }}
            </style>
        </head>
        <body>
            <div class="card">
                <h1>PayU Billing Sandbox</h1>
                <p style="color: #94a3b8; margin-bottom: 24px;">Complete your simulated payment for Yaar Credits.</p>
                <div class="details">
                    <div class="row"><span class="label">Txn ID:</span><span class="val">{escape(txnid)}</span></div>
                    <div class="row"><span class="label">Credits:</span><span class="val">{txn.credits} Credits</span></div>
                    <div class="row"><span class="label">Amount:</span><span class="val">Rs. {amount_str}</span></div>
                </div>
                
                <form action="/api/v1/payu/callback" method="POST">
                    <input type="hidden" name="status" value="success">
                    <input type="hidden" name="txnid" value="{escape(txnid, quote=True)}">
                    <input type="hidden" name="amount" value="{amount_str}">
                    <input type="hidden" name="productinfo" value="{escape(productinfo, quote=True)}">
                    <input type="hidden" name="firstname" value="{escape(firstname, quote=True)}">
                    <input type="hidden" name="email" value="{escape(email, quote=True)}">
                    <input type="hidden" name="key" value="mock-key">
                    <input type="hidden" name="hash" value="mock-hash">
                    <button type="submit" class="btn btn-success">Simulate Success</button>
                </form>

                <form action="/api/v1/payu/callback" method="POST">
                    <input type="hidden" name="status" value="failure">
                    <input type="hidden" name="txnid" value="{escape(txnid, quote=True)}">
                    <input type="hidden" name="amount" value="{amount_str}">
                    <input type="hidden" name="productinfo" value="{escape(productinfo, quote=True)}">
                    <input type="hidden" name="firstname" value="{escape(firstname, quote=True)}">
                    <input type="hidden" name="email" value="{escape(email, quote=True)}">
                    <input type="hidden" name="key" value="mock-key">
                    <input type="hidden" name="hash" value="mock-hash">
                    <button type="submit" class="btn btn-fail">Simulate Failure</button>
                </form>
            </div>
        </body>
        </html>
        """
        return HTMLResponse(content=html)

    # Real PayU integration
    key = settings.payu_merchant_key
    salt = settings.payu_merchant_salt
    gateway_url = "https://test.payu.in/_payment" if settings.payu_sandbox else "https://secure.payu.in/_payment"

    udf1 = udf2 = udf3 = udf4 = udf5 = ""
    hash_string = f"{key}|{txnid}|{amount_str}|{productinfo}|{firstname}|{email}|{udf1}|{udf2}|{udf3}|{udf4}|{udf5}||||||{salt}"
    req_hash = hashlib.sha512(hash_string.encode('utf-8')).hexdigest().lower()

    callback_url = f"{settings.cloud_run_base_url or str(request.base_url).rstrip('/')}{settings.api_v1_prefix}/payu/callback"

    html = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <title>Redirecting to PayU...</title>
    </head>
    <body onload="document.forms['payu_form'].submit();">
        <p>Please wait, redirecting to payment gateway...</p>
        <form name="payu_form" action="{gateway_url}" method="POST">
            <input type="hidden" name="key" value="{escape(key, quote=True)}">
            <input type="hidden" name="txnid" value="{escape(txnid, quote=True)}">
            <input type="hidden" name="amount" value="{amount_str}">
            <input type="hidden" name="productinfo" value="{escape(productinfo, quote=True)}">
            <input type="hidden" name="firstname" value="{escape(firstname, quote=True)}">
            <input type="hidden" name="email" value="{escape(email, quote=True)}">
            <input type="hidden" name="phone" value="{escape(phone, quote=True)}">
            <input type="hidden" name="surl" value="{escape(callback_url, quote=True)}">
            <input type="hidden" name="furl" value="{escape(callback_url, quote=True)}">
            <input type="hidden" name="hash" value="{req_hash}">
        </form>
    </body>
    </html>
    """
    return HTMLResponse(content=html)


@router.post("/callback", response_class=HTMLResponse)
async def payu_callback(request: Request, db: AsyncSession = Depends(get_session)):
    _require_payments_enabled()
    form_data = await request.form()
    status = form_data.get("status")
    txnid = form_data.get("txnid")
    amount = form_data.get("amount")
    productinfo = form_data.get("productinfo")
    firstname = form_data.get("firstname")
    email = form_data.get("email")
    posted_hash = form_data.get("hash")
    key = form_data.get("key")

    logger.info("payu_callback_received", status=status, txnid=txnid, amount=amount)

    if not all([status, txnid, amount, productinfo, firstname, email, posted_hash, key]):
        raise HTTPException(status_code=400, detail="Incomplete payment callback")

    stmt = (
        select(SupplierPaymentTransaction)
        .where(SupplierPaymentTransaction.txnid == txnid)
        .with_for_update()
    )
    res = await db.execute(stmt)
    txn = res.scalar_one_or_none()
    if not txn:
        raise HTTPException(status_code=404, detail="Transaction not found")

    supplier = await db.get(Supplier, txn.supplier_id)
    supplier_user = await db.get(User, supplier.user_id) if supplier else None
    if not supplier:
        raise HTTPException(status_code=409, detail="Payment transaction has no supplier")

    is_valid = False
    if not settings.payu_merchant_key or not settings.payu_merchant_salt:
        is_valid = settings.app_env == "local"
    else:
        salt = settings.payu_merchant_salt
        udf10 = udf9 = udf8 = udf7 = udf6 = udf5 = udf4 = udf3 = udf2 = udf1 = ""
        try:
            callback_amount = Decimal(str(amount)).quantize(Decimal("0.01"))
            transaction_amount = Decimal(str(txn.amount)).quantize(Decimal("0.01"))
        except (InvalidOperation, ValueError):
            raise HTTPException(status_code=400, detail="Invalid payment amount")
        expected_product = f"{txn.credits} Credits Package"
        if (
            key != settings.payu_merchant_key
            or callback_amount != transaction_amount
            or productinfo != expected_product
        ):
            raise HTTPException(status_code=400, detail="Payment callback does not match transaction")
        amount_val = f"{callback_amount:.2f}"
        hash_string = f"{salt}|{status}|{udf10}|{udf9}|{udf8}|{udf7}|{udf6}|{udf5}|{udf4}|{udf3}|{udf2}|{udf1}|{email}|{firstname}|{productinfo}|{amount_val}|{txnid}|{key}"
        calculated_hash = hashlib.sha512(hash_string.encode('utf-8')).hexdigest().lower()
        if hmac.compare_digest(calculated_hash, str(posted_hash).lower()):
            is_valid = True
        else:
            logger.warning("payu_callback_hash_mismatch", txnid=txnid)

    if not is_valid:
        raise HTTPException(status_code=400, detail="Invalid payment callback signature")

    if status == "success" and txn.status == PaymentStatus.success:
        await deliver_pending_outbox(db, f"payu:{txnid}")
        return HTMLResponse(
            "<!doctype html><html><body><h1>Payment already processed</h1>"
            "<p>Your credits were previously added to your account.</p></body></html>"
        )

    if status == "success" and txn.status == PaymentStatus.pending:
        txn.status = PaymentStatus.success
        supplier.credit_balance += txn.credits

        cred_txn = SupplierCreditTransaction(
            supplier_id=supplier.id,
            transaction_type=CreditTransactionType.purchase,
            amount=txn.credits,
            balance_after=supplier.credit_balance,
            description=f"Purchased package of {txn.credits} credits via PayU",
            metadata_json={"payu_txnid": txnid, "amount": float(txn.amount)}
        )
        db.add(cred_txn)
        if supplier_user and supplier_user.phone:
            notif_body = (
                f"💳 **Credits Purchased Successfully!**\n\n"
                f"Package: **{txn.credits} Credits**\n"
                f"Amount: Rs. {txn.amount}\n"
                f"Transaction ID: {txnid}\n\n"
                f"Your updated balance is **{supplier.credit_balance} Credits**.\n\n"
                f"Thank you for using Yaar!"
            )
            queue_outbox_message(
                db,
                source_message_id=f"payu:{txnid}",
                index=0,
                to_phone=supplier_user.phone,
                kind="text",
                body=notif_body,
            )
        await db.commit()
        await deliver_pending_outbox(db, f"payu:{txnid}")

        html = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Payment Successful</title>
            <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;600;800&display=swap" rel="stylesheet">
            <style>
                body {{
                    font-family: 'Outfit', sans-serif;
                    background: linear-gradient(135deg, #022c22, #064e3b);
                    color: #f1f5f9;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    min-height: 100vh;
                    margin: 0;
                }}
                .card {{
                    background: rgba(6, 78, 59, 0.4);
                    backdrop-filter: blur(16px);
                    border: 1px solid rgba(16, 185, 129, 0.2);
                    border-radius: 24px;
                    padding: 40px;
                    max-width: 450px;
                    width: 100%;
                    box-shadow: 0 20px 25px -5px rgba(0, 0, 0, 0.5);
                    text-align: center;
                }}
                .success-icon {{
                    font-size: 60px;
                    color: #34d399;
                    margin-bottom: 20px;
                }}
                h1 {{
                    font-size: 28px;
                    font-weight: 800;
                    color: #34d399;
                    margin-bottom: 16px;
                }}
                p {{ color: #a7f3d0; line-height: 1.6; margin-bottom: 24px; }}
            </style>
        </head>
        <body>
            <div class="card">
                <div class="success-icon">✓</div>
                <h1>Payment Successful!</h1>
                <p>We have successfully credited {txn.credits} Credits to your Yaar supplier account. You can now close this tab and continue using Yaar on WhatsApp.</p>
            </div>
        </body>
        </html>
        """
        return HTMLResponse(content=html)
    else:
        if status != "success" and txn.status == PaymentStatus.pending:
            txn.status = PaymentStatus.failed
            await db.commit()

        html = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Payment Failed</title>
            <link href="https://fonts.googleapis.com/css2?family=Outfit:wght@300;400;600;800&display=swap" rel="stylesheet">
            <style>
                body {{
                    font-family: 'Outfit', sans-serif;
                    background: linear-gradient(135deg, #450a0a, #7f1d1d);
                    color: #f1f5f9;
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    min-height: 100vh;
                    margin: 0;
                }}
                .card {{
                    background: rgba(127, 29, 29, 0.4);
                    backdrop-filter: blur(16px);
                    border: 1px solid rgba(239, 68, 68, 0.2);
                    border-radius: 24px;
                    padding: 40px;
                    max-width: 450px;
                    width: 100%;
                    box-shadow: 0 20px 25px -5px rgba(0, 0, 0, 0.5);
                    text-align: center;
                }}
                .error-icon {{
                    font-size: 60px;
                    color: #f87171;
                    margin-bottom: 20px;
                }}
                h1 {{
                    font-size: 28px;
                    font-weight: 800;
                    color: #f87171;
                    margin-bottom: 16px;
                }}
                p {{ color: #fca5a5; line-height: 1.6; margin-bottom: 24px; }}
            </style>
        </head>
        <body>
            <div class="card">
                <div class="error-icon">✗</div>
                <h1>Payment Failed</h1>
                <p>We were unable to process your payment for Yaar Credits. Please try again or contact support if the amount was debited from your account.</p>
            </div>
        </body>
        </html>
        """
        return HTMLResponse(content=html)
