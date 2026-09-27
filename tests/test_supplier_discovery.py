from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services.supplier_discovery import _distance_km, discover_supplier_places


def test_distance_km_is_zero_for_same_point() -> None:
    assert _distance_km(23.0225, 72.5714, 23.0225, 72.5714) == 0


@pytest.mark.asyncio
async def test_supplier_discovery_filters_results_outside_requested_radius(monkeypatch) -> None:
    monkeypatch.setattr("app.services.supplier_discovery.settings.google_places_api_key", "test-key")
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.json.return_value = {
        "places": [
            {
                "id": "nearby-id",
                "displayName": {"text": "Nearby Fasteners"},
                "formattedAddress": "Ahmedabad",
                "location": {"latitude": 23.023, "longitude": 72.572},
                "internationalPhoneNumber": "+91 90000 00000",
                "googleMapsUri": "https://maps.google.com/?cid=nearby",
            },
            {
                "id": "far-id",
                "displayName": {"text": "Far Fasteners"},
                "formattedAddress": "Surat",
                "location": {"latitude": 21.1702, "longitude": 72.8311},
                "googleMapsUri": "https://maps.google.com/?cid=far",
            },
        ]
    }
    client = AsyncMock()
    client.post.return_value = response
    context = AsyncMock()
    context.__aenter__.return_value = client
    monkeypatch.setattr("app.services.supplier_discovery.httpx.AsyncClient", lambda **_: context)

    result = await discover_supplier_places(
        latitude=23.0225,
        longitude=72.5714,
        radius_km=10,
        query="fastener suppliers",
        max_results=20,
    )

    assert result["count"] == 1
    assert result["items"][0]["place_id"] == "nearby-id"
    assert result["items"][0]["phone_number"] == "+91 90000 00000"
    assert result["phone_count"] == 1
    assert result["temporary"] is True
    assert result["export_policy"] == "place_ids_only"


@pytest.mark.asyncio
async def test_supplier_discovery_requires_google_places_key(monkeypatch) -> None:
    monkeypatch.setattr("app.services.supplier_discovery.settings.google_places_api_key", "")

    with pytest.raises(ValueError, match="GOOGLE_PLACES_API_KEY"):
        await discover_supplier_places(
            latitude=23.0225,
            longitude=72.5714,
            radius_km=10,
            query="fastener suppliers",
            max_results=20,
        )


@pytest.mark.asyncio
async def test_supplier_discovery_excludes_closed_and_duplicate_places(monkeypatch) -> None:
    monkeypatch.setattr("app.services.supplier_discovery.settings.google_places_api_key", "test-key")
    response = MagicMock()
    response.raise_for_status.return_value = None
    response.json.return_value = {
        "places": [
            {
                "id": "open-id",
                "displayName": {"text": "Open Fasteners"},
                "location": {"latitude": 23.023, "longitude": 72.572},
                "businessStatus": "OPERATIONAL",
            },
            {
                "id": "open-id",
                "displayName": {"text": "Duplicate Open Fasteners"},
                "location": {"latitude": 23.023, "longitude": 72.572},
                "businessStatus": "OPERATIONAL",
            },
            {
                "id": "closed-id",
                "displayName": {"text": "Closed Fasteners"},
                "location": {"latitude": 23.024, "longitude": 72.573},
                "businessStatus": "CLOSED_PERMANENTLY",
            },
        ]
    }
    client = AsyncMock()
    client.post.return_value = response
    context = AsyncMock()
    context.__aenter__.return_value = client
    monkeypatch.setattr("app.services.supplier_discovery.httpx.AsyncClient", lambda **_: context)

    result = await discover_supplier_places(
        latitude=23.0225,
        longitude=72.5714,
        radius_km=10,
        query="fastener suppliers",
        max_results=20,
    )

    assert [item["place_id"] for item in result["items"]] == ["open-id"]
