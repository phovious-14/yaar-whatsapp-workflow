from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inquiry import Inquiry, InquiryStatus
from app.models.quote import Quote
from app.models.user import Buyer, User, UserRole
from app.services.mobile_push import MobilePushMessage, MobilePushService


@dataclass(frozen=True, slots=True)
class BuyerWeeklyDigest:
    title: str
    body: str
    metrics: dict[str, int]


async def build_buyer_weekly_digest(
    session: AsyncSession,
    buyer: Buyer,
    *,
    now: datetime | None = None,
) -> BuyerWeeklyDigest | None:
    current = now or datetime.now(UTC)
    since = current - timedelta(days=7)
    quote_count = int(
        (
            await session.execute(
                select(func.count(Quote.id))
                .join(Inquiry, Inquiry.id == Quote.inquiry_id)
                .where(
                    Inquiry.buyer_id == buyer.id,
                    Quote.is_current.is_(True),
                    Quote.created_at >= since,
                )
            )
        ).scalar_one()
        or 0
    )
    needs_action = int(
        (
            await session.execute(
                select(func.count(Inquiry.id)).where(
                    Inquiry.buyer_id == buyer.id,
                    Inquiry.updated_at >= since,
                    Inquiry.status.in_(
                        {
                            InquiryStatus.missing_specs,
                            InquiryStatus.quotes_ready,
                            InquiryStatus.buyer_reviewing,
                            InquiryStatus.human_review,
                        }
                    ),
                )
            )
        ).scalar_one()
        or 0
    )
    confirmed = int(
        (
            await session.execute(
                select(func.count(Inquiry.id)).where(
                    Inquiry.buyer_id == buyer.id,
                    Inquiry.updated_at >= since,
                    Inquiry.status == InquiryStatus.supplier_selected,
                )
            )
        ).scalar_one()
        or 0
    )
    expiring = int(
        (
            await session.execute(
                select(func.count(Inquiry.id)).where(
                    Inquiry.buyer_id == buyer.id,
                    Inquiry.expires_at > current,
                    Inquiry.expires_at <= current + timedelta(hours=48),
                    Inquiry.status.in_(
                        {
                            InquiryStatus.waiting_for_quotes,
                            InquiryStatus.quotes_ready,
                            InquiryStatus.buyer_reviewing,
                        }
                    ),
                )
            )
        ).scalar_one()
        or 0
    )
    metrics = {
        "new_quotes": quote_count,
        "needs_action": needs_action,
        "confirmed": confirmed,
        "expiring": expiring,
    }
    if not any(metrics.values()):
        return None

    parts = []
    if quote_count:
        parts.append(f"{quote_count} naye quote{'s' if quote_count != 1 else ''}")
    if needs_action:
        parts.append(f"{needs_action} request{'s' if needs_action != 1 else ''} aapka wait kar rahi hain")
    if expiring:
        parts.append(f"{expiring} expiry ke paas")
    if confirmed:
        parts.append(f"{confirmed} supplier confirm")
    return BuyerWeeklyDigest(
        title="Iss hafte ka sourcing scene",
        body="; ".join(parts) + ". Yaar kholo aur next action nipta do.",
        metrics=metrics,
    )


async def send_weekly_buyer_digests(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    current = now or datetime.now(UTC)
    rows = (
        await session.execute(
            select(User, Buyer)
            .join(Buyer, Buyer.user_id == User.id)
            .where(User.is_active.is_(True), User.role == UserRole.buyer)
        )
    ).all()
    sent = 0
    skipped = 0
    for user, buyer in rows:
        metadata = dict(buyer.metadata_json or {})
        if not metadata.get("expo_push_token") or metadata.get("weekly_digest_enabled", True) is False:
            skipped += 1
            continue
        last_digest = metadata.get("last_weekly_digest_at")
        if last_digest:
            try:
                last_sent = datetime.fromisoformat(str(last_digest).replace("Z", "+00:00"))
                if last_sent.tzinfo is None:
                    last_sent = last_sent.replace(tzinfo=UTC)
                if current - last_sent < timedelta(days=6):
                    skipped += 1
                    continue
            except ValueError:
                pass
        digest = await build_buyer_weekly_digest(session, buyer, now=current)
        if not digest:
            skipped += 1
            continue
        iso_year, iso_week, _ = current.isocalendar()
        result = await MobilePushService().send_to_phone(
            session,
            MobilePushMessage(
                to_phone=user.phone,
                title=digest.title,
                body=digest.body,
                data={"event": "weekly_sourcing_digest", "persona": "buyer", **digest.metrics},
                category="digest",
                event_key=f"weekly-digest:{user.id}:{iso_year}-{iso_week}",
            ),
        )
        if result:
            sent += 1
        else:
            skipped += 1
    await session.commit()
    return {"sent": sent, "skipped": skipped}
