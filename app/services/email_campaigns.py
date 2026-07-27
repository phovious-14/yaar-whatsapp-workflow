import base64
import hashlib
import hmac
import html
import json
import re
import time
from datetime import UTC, datetime
from html.parser import HTMLParser
from urllib.parse import quote

import httpx

from app.core.config import settings
from app.models.email_campaign import EmailCampaign, EmailCampaignRecipient, WaitlistContact


class _PlainTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        value = data.strip()
        if value:
            self.parts.append(value)


def _html_to_text(value: str) -> str:
    parser = _PlainTextParser()
    parser.feed(value)
    return "\n\n".join(parser.parts)


def _personalize(
    value: str,
    recipient: EmailCampaignRecipient,
    *,
    escape_values: bool = True,
) -> str:
    name = recipient.name or "there"
    email_address = recipient.email
    if escape_values:
        name = html.escape(name)
        email_address = html.escape(email_address)
    return (
        value.replace("{{first_name}}", name)
        .replace("{{email}}", email_address)
    )


def create_unsubscribe_token(contact: WaitlistContact) -> str:
    issued_at = int(time.time())
    payload = f"{contact.id}.{issued_at}"
    signature = hmac.new(
        settings.email_unsubscribe_secret.encode(),
        payload.encode(),
        hashlib.sha256,
    ).digest()
    encoded_signature = base64.urlsafe_b64encode(signature).decode().rstrip("=")
    return f"{payload}.{encoded_signature}"


def verify_unsubscribe_token(token: str, max_age_seconds: int = 315_360_000) -> str | None:
    try:
        contact_id, issued_raw, supplied = token.split(".", 2)
        issued_at = int(issued_raw)
        if issued_at > int(time.time()) + 300:
            return None
        if int(time.time()) - issued_at > max_age_seconds:
            return None
        payload = f"{contact_id}.{issued_at}"
        expected = base64.urlsafe_b64encode(
            hmac.new(
                settings.email_unsubscribe_secret.encode(),
                payload.encode(),
                hashlib.sha256,
            ).digest()
        ).decode().rstrip("=")
        return contact_id if hmac.compare_digest(supplied, expected) else None
    except (TypeError, ValueError):
        return None


def render_campaign_email(
    campaign: EmailCampaign,
    recipient: EmailCampaignRecipient,
    contact: WaitlistContact,
) -> tuple[str, str, str]:
    unsubscribe_url = (
        f"{settings.email_public_base_url.rstrip('/')}/unsubscribe"
        f"?token={quote(create_unsubscribe_token(contact))}"
    )
    if campaign.html_body:
        visual_html = _personalize(campaign.html_body, recipient)
        footer = (
            '<table role="presentation" width="100%" cellspacing="0" cellpadding="0">'
            '<tr><td align="center" style="padding:20px;color:#71717a;font:12px Arial,sans-serif">'
            "You joined the Yaar early-access waitlist. "
            f'<a href="{html.escape(unsubscribe_url, quote=True)}" style="color:#52525b">'
            "Unsubscribe</a></td></tr></table>"
        )
        if re.search(r"</body\s*>", visual_html, flags=re.IGNORECASE):
            visual_html = re.sub(
                r"</body\s*>",
                footer + "</body>",
                visual_html,
                count=1,
                flags=re.IGNORECASE,
            )
        else:
            visual_html += footer
        plain = _personalize(
            campaign.plain_text or _html_to_text(campaign.html_body),
            recipient,
            escape_values=False,
        )
        plain += f"\n\nUnsubscribe: {unsubscribe_url}"
        return visual_html, plain, unsubscribe_url

    greeting = f"Hi {recipient.name.strip()}," if recipient.name else "Hello,"
    paragraphs = [
        f"<p style=\"margin:0 0 18px;color:#3f3f46;line-height:1.7\">"
        f"{html.escape(part).replace(chr(10), '<br>')}</p>"
        for part in campaign.body_text.split("\n\n")
        if part.strip()
    ]
    cta = ""
    if campaign.cta_label and campaign.cta_url:
        cta = (
            '<p style="margin:28px 0">'
            f'<a href="{html.escape(campaign.cta_url, quote=True)}" '
            'style="display:inline-block;background:#f97316;color:#fff;'
            'text-decoration:none;font-weight:700;padding:13px 20px;border-radius:6px">'
            f"{html.escape(campaign.cta_label)}</a></p>"
        )
    preview = html.escape(campaign.preview_text or campaign.subject)
    document = f"""<!doctype html>
<html><body style="margin:0;background:#f4f4f5;font-family:Arial,sans-serif">
<div style="display:none;max-height:0;overflow:hidden">{preview}</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0">
<tr><td align="center" style="padding:32px 16px">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0"
 style="max-width:620px;background:#fff;border:1px solid #e4e4e7">
<tr><td style="padding:24px 32px;border-top:4px solid #f97316">
<div style="font-weight:800;font-size:20px;color:#18181b">YAAR</div>
</td></tr>
<tr><td style="padding:8px 32px 32px">
<p style="margin:0 0 18px;color:#3f3f46">{html.escape(greeting)}</p>
<h1 style="margin:0 0 20px;font-size:28px;line-height:1.25;color:#18181b">
{html.escape(campaign.headline)}</h1>
{''.join(paragraphs)}
{cta}
<p style="margin:28px 0 0;color:#52525b;line-height:1.6">Regards,<br>
The Yaar team</p>
</td></tr>
<tr><td style="padding:20px 32px;background:#fafafa;color:#71717a;font-size:12px">
You joined the Yaar early-access waitlist.
<a href="{html.escape(unsubscribe_url, quote=True)}" style="color:#52525b">
Unsubscribe</a>
</td></tr>
</table></td></tr></table></body></html>"""
    plain = (
        f"{greeting}\n\n{campaign.headline}\n\n{campaign.body_text}\n\n"
        + (
            f"{campaign.cta_label}: {campaign.cta_url}\n\n"
            if campaign.cta_label and campaign.cta_url
            else ""
        )
        + f"Unsubscribe: {unsubscribe_url}"
    )
    return document, plain, unsubscribe_url


async def send_resend_email(
    *,
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    idempotency_key: str,
    unsubscribe_url: str | None = None,
) -> str:
    if not settings.email_campaigns_enabled or not settings.resend_api_key:
        raise RuntimeError("Email delivery is not configured")
    headers = {
        "Authorization": f"Bearer {settings.resend_api_key}",
        "Content-Type": "application/json",
        "Idempotency-Key": idempotency_key,
    }
    message_headers = {}
    if unsubscribe_url:
        message_headers = {
            "List-Unsubscribe": f"<{unsubscribe_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        }
    payload = {
        "from": f"{settings.email_from_name} <{settings.email_from_address}>",
        "to": [to_email],
        "subject": subject,
        "html": html_body,
        "text": text_body,
        "reply_to": settings.email_reply_to,
        "headers": message_headers,
    }
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post("https://api.resend.com/emails", headers=headers, json=payload)
    if response.status_code >= 300:
        raise RuntimeError(f"Resend rejected the email with status {response.status_code}")
    message_id = response.json().get("id")
    if not message_id:
        raise RuntimeError("Resend response did not include an email id")
    return str(message_id)


def verify_resend_webhook(
    body: bytes,
    message_id: str | None,
    timestamp: str | None,
    signature_header: str | None,
    tolerance_seconds: int = 300,
) -> bool:
    if not all([settings.resend_webhook_secret, message_id, timestamp, signature_header]):
        return False
    try:
        timestamp_int = int(timestamp)
        if abs(int(time.time()) - timestamp_int) > tolerance_seconds:
            return False
        secret = settings.resend_webhook_secret
        if secret.startswith("whsec_"):
            secret = secret[6:]
        padding = "=" * (-len(secret) % 4)
        key = base64.b64decode(secret + padding)
        signed = f"{message_id}.{timestamp}.".encode() + body
        expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
        supplied = [
            value.split(",", 1)[1]
            for value in signature_header.split()
            if value.startswith("v1,")
        ]
        return any(hmac.compare_digest(value, expected) for value in supplied)
    except (ValueError, TypeError):
        return False


def webhook_event_time(payload: dict) -> datetime:
    raw = payload.get("created_at")
    if isinstance(raw, str):
        try:
            return datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            pass
    return datetime.now(UTC)
