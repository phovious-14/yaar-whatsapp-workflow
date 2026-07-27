import base64
import hashlib
import hmac
import time
from datetime import UTC, datetime

from app.core.config import settings
from app.models.email_campaign import EmailCampaign, EmailCampaignRecipient, WaitlistContact
from app.services.email_campaigns import (
    create_unsubscribe_token,
    render_campaign_email,
    verify_resend_webhook,
    verify_unsubscribe_token,
)


def contact() -> WaitlistContact:
    return WaitlistContact(
        id="9eb7ca4d-46e5-44ae-b8e1-7cddbb8d02c0",
        email="buyer@example.com",
        name="A & B Works",
        created_at=datetime.now(UTC),
        email_consent=True,
        email_status="active",
        role="seeker",
        referral_count=0,
        is_bumped=False,
        meta={},
    )


def campaign() -> EmailCampaign:
    return EmailCampaign(
        id="71e37577-600d-4c04-a29c-95a081645224",
        name="Early access",
        subject="Yaar is ready",
        preview_text="Your early access is here",
        headline="Welcome <early user>",
        body_text="We are opening access.\n\nYour feedback matters.",
        cta_label="Open Yaar",
        cta_url="https://yaar.buzz/start?x=1&y=2",
        status="draft",
        audience_filter={},
        from_name="Yaar",
        from_address="updates@yaar.buzz",
        recipient_count=0,
    )


def test_unsubscribe_token_round_trip(monkeypatch) -> None:
    monkeypatch.setattr(settings, "email_unsubscribe_secret", "s" * 64)
    token = create_unsubscribe_token(contact())
    assert verify_unsubscribe_token(token) == contact().id
    assert verify_unsubscribe_token(token + "broken") is None


def test_campaign_renderer_escapes_user_visible_html(monkeypatch) -> None:
    monkeypatch.setattr(settings, "email_unsubscribe_secret", "s" * 64)
    recipient = EmailCampaignRecipient(
        id="8ccace53-e47d-4609-b167-124cf3f6e0c0",
        campaign_id=campaign().id,
        contact_id=contact().id,
        email=contact().email,
        name=contact().name,
        status="queued",
        attempts=0,
    )
    html_body, text_body, unsubscribe_url = render_campaign_email(
        campaign(), recipient, contact()
    )
    assert "Welcome &lt;early user&gt;" in html_body
    assert "A &amp; B Works" in html_body
    assert "x=1&amp;y=2" in html_body
    assert "unsubscribe?token=" in unsubscribe_url
    assert "Your feedback matters." in text_body


def test_visual_campaign_renderer_enforces_unsubscribe(monkeypatch) -> None:
    monkeypatch.setattr(settings, "email_unsubscribe_secret", "s" * 64)
    visual_campaign = campaign()
    visual_campaign.html_body = (
        "<html><body><h1>Hello {{first_name}}</h1><p>{{email}}</p></body></html>"
    )
    visual_campaign.plain_text = "Hello {{first_name}}"
    recipient = EmailCampaignRecipient(
        id="8ccace53-e47d-4609-b167-124cf3f6e0c0",
        campaign_id=visual_campaign.id,
        contact_id=contact().id,
        email=contact().email,
        name="<Person>",
        status="queued",
        attempts=0,
    )

    html_body, text_body, _ = render_campaign_email(
        visual_campaign, recipient, contact()
    )

    assert "Hello &lt;Person&gt;" in html_body
    assert "Unsubscribe" in html_body
    assert html_body.index("Unsubscribe") < html_body.index("</body>")
    assert "Hello <Person>" in text_body


def test_resend_webhook_signature(monkeypatch) -> None:
    raw_secret = b"webhook-signing-secret"
    encoded_secret = base64.b64encode(raw_secret).decode().rstrip("=")
    monkeypatch.setattr(settings, "resend_webhook_secret", f"whsec_{encoded_secret}")
    message_id = "evt_123"
    timestamp = str(int(time.time()))
    body = b'{"type":"email.delivered"}'
    expected = base64.b64encode(
        hmac.new(
            raw_secret,
            f"{message_id}.{timestamp}.".encode() + body,
            hashlib.sha256,
        ).digest()
    ).decode()
    assert verify_resend_webhook(
        body, message_id, timestamp, f"v1,{expected}"
    )
    assert not verify_resend_webhook(
        body + b" ", message_id, timestamp, f"v1,{expected}"
    )
