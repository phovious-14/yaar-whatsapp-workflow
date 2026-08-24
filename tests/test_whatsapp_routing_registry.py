import time
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.routes.admin import _routing_phone_parts
from app.models.whatsapp_routing_rule import WhatsAppRoutingRule
from app.services.whatsapp_routing_registry import (
    WhatsAppRoutingRegistry,
    WhatsAppRoutingSnapshot,
)


def _rule(phone: str, **values) -> WhatsAppRoutingRule:
    return WhatsAppRoutingRule(
        country_code="91",
        national_number=phone[-10:],
        phone_e164=phone,
        target_environment=values.pop("target_environment", "staging"),
        enabled=values.pop("enabled", True),
        expires_at=values.pop("expires_at", None),
        released_at=values.pop("released_at", None),
        status_forward_until=values.pop("status_forward_until", None),
        deleted_at=values.pop("deleted_at", None),
        **values,
    )


@pytest.mark.asyncio
async def test_routing_registry_loads_active_numbers_and_caches_them() -> None:
    result = MagicMock()
    result.scalars.return_value.all.return_value = [
        _rule("919876543210"),
        _rule("919000000001"),
    ]
    session = AsyncMock()
    session.execute.return_value = result
    registry = WhatsAppRoutingRegistry(ttl_seconds=60)

    first = await registry.active_numbers(session)
    second = await registry.active_numbers(session)

    assert first == {"919876543210", "919000000001"}
    assert second == first
    session.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_routing_registry_uses_recent_cache_during_database_failure() -> None:
    session = AsyncMock()
    session.execute.side_effect = RuntimeError("database unavailable")
    registry = WhatsAppRoutingRegistry(ttl_seconds=0, stale_ttl_seconds=300)
    registry._snapshot = WhatsAppRoutingSnapshot(
        staging_numbers=frozenset({"919876543210"}),
    )
    registry._loaded_at = time.monotonic() - 10

    assert await registry.active_numbers(session) == {"919876543210"}


@pytest.mark.asyncio
async def test_routing_registry_matches_normalized_phone() -> None:
    result = MagicMock()
    result.scalars.return_value.all.return_value = [_rule("919876543210")]
    session = AsyncMock()
    session.execute.return_value = result
    registry = WhatsAppRoutingRegistry()

    assert await registry.is_staging_phone(session, "+91 98765 43210") is True
    assert await registry.is_staging_phone(session, "not-a-phone") is False


def test_expired_and_disabled_routes_are_quarantined() -> None:
    now = datetime.now(UTC)
    snapshot = WhatsAppRoutingRegistry._build_snapshot(
        [
            _rule("919000000001", expires_at=now - timedelta(seconds=1)),
            _rule("919000000002", enabled=False),
        ],
        now,
    )

    assert snapshot.decision("919000000001") == "quarantined"
    assert snapshot.decision("919000000002") == "quarantined"
    assert snapshot.status_staging_numbers == {"919000000001", "919000000002"}


def test_released_route_goes_to_production_immediately_for_messages_and_statuses() -> None:
    now = datetime.now(UTC)
    snapshot = WhatsAppRoutingRegistry._build_snapshot(
        [
            _rule(
                "919000000001",
                target_environment="production",
                released_at=now,
                status_forward_until=now + timedelta(days=7),
            )
        ],
        now,
    )

    assert snapshot.decision("919000000001") == "production"
    assert snapshot.status_staging_numbers == set()


def test_routing_phone_fields_build_canonical_identity() -> None:
    assert _routing_phone_parts("+91", "09876 543210") == (
        "91",
        "9876543210",
        "919876543210",
    )
