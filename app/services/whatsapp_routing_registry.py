import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.phone import PhoneNormalizationError, normalize_phone
from app.models.whatsapp_routing_rule import WhatsAppRoutingRule


logger = structlog.get_logger(__name__)
RoutingState = Literal["staging", "quarantined", "production"]


class RoutingRegistryUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class WhatsAppRoutingSnapshot:
    staging_numbers: frozenset[str] = frozenset()
    quarantined_numbers: frozenset[str] = frozenset()
    status_staging_numbers: frozenset[str] = frozenset()

    def decision(self, canonical_phone: str) -> RoutingState:
        if canonical_phone in self.staging_numbers:
            return "staging"
        if canonical_phone in self.quarantined_numbers:
            return "quarantined"
        return "production"


class WhatsAppRoutingRegistry:
    def __init__(self, ttl_seconds: int = 30, stale_ttl_seconds: int = 300) -> None:
        self.ttl_seconds = ttl_seconds
        self.stale_ttl_seconds = stale_ttl_seconds
        self._snapshot = WhatsAppRoutingSnapshot()
        self._loaded_at = 0.0
        self._lock = asyncio.Lock()

    def invalidate(self) -> None:
        self._loaded_at = 0.0

    @staticmethod
    def _build_snapshot(
        rules: list[WhatsAppRoutingRule],
        now: datetime,
    ) -> WhatsAppRoutingSnapshot:
        staging: set[str] = set()
        quarantined: set[str] = set()
        status_staging: set[str] = set()
        for rule in rules:
            if rule.deleted_at is not None:
                continue
            if rule.released_at is not None or rule.target_environment == "production":
                if rule.status_forward_until and rule.status_forward_until > now:
                    status_staging.add(rule.phone_e164)
                continue
            effective = rule.enabled and (rule.expires_at is None or rule.expires_at > now)
            if effective:
                staging.add(rule.phone_e164)
            else:
                quarantined.add(rule.phone_e164)
            status_staging.add(rule.phone_e164)
        return WhatsAppRoutingSnapshot(
            staging_numbers=frozenset(staging),
            quarantined_numbers=frozenset(quarantined),
            status_staging_numbers=frozenset(status_staging),
        )

    async def snapshot(self, session: AsyncSession) -> WhatsAppRoutingSnapshot:
        now_monotonic = time.monotonic()
        if self._loaded_at and now_monotonic - self._loaded_at < self.ttl_seconds:
            return self._snapshot

        async with self._lock:
            now_monotonic = time.monotonic()
            if self._loaded_at and now_monotonic - self._loaded_at < self.ttl_seconds:
                return self._snapshot
            try:
                rows = await session.execute(
                    select(WhatsAppRoutingRule).where(
                        WhatsAppRoutingRule.deleted_at.is_(None),
                    )
                )
                self._snapshot = self._build_snapshot(
                    list(rows.scalars().all()),
                    datetime.now(UTC),
                )
                self._loaded_at = now_monotonic
                return self._snapshot
            except Exception as exc:
                cache_age = now_monotonic - self._loaded_at if self._loaded_at else None
                if cache_age is not None and cache_age <= self.stale_ttl_seconds:
                    logger.warning(
                        "whatsapp_routing_registry_stale_cache",
                        cache_age_seconds=cache_age,
                    )
                    return self._snapshot
                logger.exception("whatsapp_routing_registry_unavailable")
                raise RoutingRegistryUnavailable("WhatsApp routing registry is unavailable") from exc

    async def active_numbers(self, session: AsyncSession) -> set[str]:
        return set((await self.snapshot(session)).staging_numbers)

    async def decision_for_phone(
        self,
        session: AsyncSession,
        phone: str | None,
    ) -> RoutingState:
        if not phone:
            return "production"
        try:
            canonical = normalize_phone(phone)
        except PhoneNormalizationError:
            return "production"
        return (await self.snapshot(session)).decision(canonical)

    async def is_staging_phone(self, session: AsyncSession, phone: str | None) -> bool:
        return await self.decision_for_phone(session, phone) == "staging"


whatsapp_routing_registry = WhatsAppRoutingRegistry()
