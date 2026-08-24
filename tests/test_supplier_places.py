import pytest

from app.models.user import Supplier
from app.services.supplier_places import resolve_google_maps_place, supplier_contact_place


@pytest.mark.asyncio
async def test_full_google_maps_url_resolves_coordinates_without_places_key(monkeypatch) -> None:
    monkeypatch.setattr("app.services.supplier_places.settings.google_places_api_key", "")

    place = await resolve_google_maps_place(
        "https://www.google.com/maps/place/Jagruti+Hardware/@23.0225,72.5714,17z"
    )

    assert place["display_name"] == "Jagruti Hardware"
    assert place["latitude"] == 23.0225
    assert place["longitude"] == 72.5714
    assert place["resolved_by"] == "url_coordinates"


@pytest.mark.asyncio
async def test_google_maps_resolver_rejects_non_google_hosts() -> None:
    with pytest.raises(ValueError, match="valid HTTPS Google Maps"):
        await resolve_google_maps_place("https://example.com/maps/place/shop")


def test_supplier_contact_place_uses_stored_shop_reference() -> None:
    supplier = Supplier(
        shop_name="Jagruti Hardware",
        location="Ahmedabad",
        metadata_json={
            "shop_maps_url": "https://www.google.com/maps/place/Jagruti+Hardware",
            "shop_address": "Vatva GIDC, Ahmedabad 382445",
        },
    )

    assert supplier_contact_place(supplier) == {
        "maps_url": "https://www.google.com/maps/place/Jagruti+Hardware",
        "formatted_address": "Vatva GIDC, Ahmedabad 382445",
    }


def test_supplier_contact_place_falls_back_to_coordinates() -> None:
    supplier = Supplier(
        shop_name="Jagruti Hardware",
        location="Ahmedabad",
        metadata_json={"gps": {"latitude": 23.0225, "longitude": 72.5714}},
    )

    place = supplier_contact_place(supplier)

    assert place["maps_url"].endswith("query=23.0225,72.5714")
    assert place["formatted_address"] == "Ahmedabad"
