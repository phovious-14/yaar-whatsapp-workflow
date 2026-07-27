from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.base import TimestampMixin, UUIDMixin


class WaitlistContact(Base):
    __tablename__ = "waitlist"

    id: Mapped[str] = mapped_column(UUID(as_uuid=False), primary_key=True)
    email: Mapped[str] = mapped_column(Text, unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    name: Mapped[str | None] = mapped_column(Text)
    city: Mapped[str | None] = mapped_column(Text)
    referral_code: Mapped[str | None] = mapped_column(Text, unique=True)
    referred_by: Mapped[str | None] = mapped_column(Text)
    position: Mapped[int | None] = mapped_column(Integer)
    referral_count: Mapped[int] = mapped_column(Integer, default=0)
    is_bumped: Mapped[bool] = mapped_column(Boolean, default=False)
    role: Mapped[str] = mapped_column(Text, default="seeker")
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    email_consent: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    consent_source: Mapped[str | None] = mapped_column(String(80))
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    email_status: Mapped[str] = mapped_column(String(24), default="active", index=True)
    unsubscribed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    suppression_reason: Mapped[str | None] = mapped_column(Text)


class EmailCampaign(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "email_campaigns"

    name: Mapped[str] = mapped_column(String(160))
    subject: Mapped[str] = mapped_column(String(240))
    preview_text: Mapped[str | None] = mapped_column(String(240))
    headline: Mapped[str] = mapped_column(String(240))
    body_text: Mapped[str] = mapped_column(Text)
    cta_label: Mapped[str | None] = mapped_column(String(80))
    cta_url: Mapped[str | None] = mapped_column(Text)
    design_json: Mapped[dict | None] = mapped_column(JSONB)
    html_body: Mapped[str | None] = mapped_column(Text)
    plain_text: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    audience_filter: Mapped[dict] = mapped_column(JSONB, default=dict)
    from_name: Mapped[str] = mapped_column(String(120))
    from_address: Mapped[str] = mapped_column(String(320))
    reply_to: Mapped[str | None] = mapped_column(String(320))
    recipient_count: Mapped[int] = mapped_column(Integer, default=0)
    test_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    launched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmailCampaignRecipient(UUIDMixin, TimestampMixin, Base):
    __tablename__ = "email_campaign_recipients"
    __table_args__ = (
        UniqueConstraint("campaign_id", "email", name="uq_email_campaign_recipient"),
    )

    campaign_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), ForeignKey("email_campaigns.id", ondelete="CASCADE"), index=True
    )
    contact_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False), ForeignKey("waitlist.id", ondelete="SET NULL"), index=True
    )
    email: Mapped[str] = mapped_column(String(320), index=True)
    name: Mapped[str | None] = mapped_column(String(200))
    status: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    provider_email_id: Mapped[str | None] = mapped_column(String(160), unique=True, index=True)
    last_error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmailDeliveryEvent(UUIDMixin, Base):
    __tablename__ = "email_delivery_events"

    recipient_id: Mapped[str | None] = mapped_column(
        UUID(as_uuid=False),
        ForeignKey("email_campaign_recipients.id", ondelete="SET NULL"),
        index=True,
    )
    provider_event_id: Mapped[str] = mapped_column(String(180), unique=True, index=True)
    event_type: Mapped[str] = mapped_column(String(80), index=True)
    payload_json: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
