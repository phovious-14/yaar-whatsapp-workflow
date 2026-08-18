import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.api.routes.admin import _routing_phone_parts
from app.services.whatsapp_routing_registry import WhatsAppRoutingRegistry


@pytest.mark.asyncio
async def test_routing_registry_loads_active_numbers_and_caches_them() -> None:
    result = MagicMock()
    result.scalars.return_value.all.return_value = ["919876543210", "919000000001"]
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
    registry._numbers = {"919876543210"}
    registry._loaded_at = time.monotonic() - 10

    assert await registry.active_numbers(session) == {"919876543210"}


@pytest.mark.asyncio
async def test_routing_registry_matches_normalized_phone() -> None:
    result = MagicMock()
    result.scalars.return_value.all.return_value = ["919876543210"]
    session = AsyncMock()
    session.execute.return_value = result
    registry = WhatsAppRoutingRegistry()

    assert await registry.is_staging_phone(session, "+91 98765 43210") is True
    assert await registry.is_staging_phone(session, "not-a-phone") is False


def test_routing_phone_fields_build_canonical_identity() -> None:
    assert _routing_phone_parts("+91", "09876 543210") == (
        "91",
        "9876543210",
        "919876543210",
    )
