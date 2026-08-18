import asyncio
import time
from datetime import UTC, datetime

import structlog
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.phone import PhoneNormalizationError, normalize_phone
from app.models.whatsapp_routing_rule import WhatsAppRoutingRule


logger = structlog.get_logger(__name__)


class RoutingRegistryUnavailable(RuntimeError):
    pass


class WhatsAppRoutingRegistry:
    def __init__(self, ttl_seconds: int = 30, stale_ttl_seconds: int = 300) -> None:
        self.ttl_seconds = ttl_seconds
        self.stale_ttl_seconds = stale_ttl_seconds
        self._numbers: set[str] = set()
        self._loaded_at = 0.0
        self._lock = asyncio.Lock()

    def invalidate(self) -> None:
        self._loaded_at = 0.0

    async def active_numbers(self, session: AsyncSession) -> set[str]:
        now_monotonic = time.monotonic()
        if self._loaded_at and now_monotonic - self._loaded_at < self.ttl_seconds:
            return set(self._numbers)

        async with self._lock:
            now_monotonic = time.monotonic()
            if self._loaded_at and now_monotonic - self._loaded_at < self.ttl_seconds:
                return set(self._numbers)
            try:
                now = datetime.now(UTC)
                rows = await session.execute(
                    select(WhatsAppRoutingRule.phone_e164).where(
                        WhatsAppRoutingRule.target_environment == "staging",
                        WhatsAppRoutingRule.enabled.is_(True),
                        WhatsAppRoutingRule.deleted_at.is_(None),
                        or_(
                            WhatsAppRoutingRule.expires_at.is_(None),
                            WhatsAppRoutingRule.expires_at > now,
                        ),
                    )
                )
                self._numbers = set(rows.scalars().all())
                self._loaded_at = now_monotonic
                return set(self._numbers)
            except Exception as exc:
                cache_age = now_monotonic - self._loaded_at if self._loaded_at else None
                if cache_age is not None and cache_age <= self.stale_ttl_seconds:
                    logger.warning("whatsapp_routing_registry_stale_cache", cache_age_seconds=cache_age)
                    return set(self._numbers)
                logger.exception("whatsapp_routing_registry_unavailable")
                raise RoutingRegistryUnavailable("WhatsApp routing registry is unavailable") from exc

    async def is_staging_phone(self, session: AsyncSession, phone: str | None) -> bool:
        if not phone:
            return False
        try:
            canonical = normalize_phone(phone)
        except PhoneNormalizationError:
            return False
        return canonical in await self.active_numbers(session)


whatsapp_routing_registry = WhatsAppRoutingRegistry()
