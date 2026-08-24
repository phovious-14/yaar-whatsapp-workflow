import re
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.supplier_place import SupplierPlace
from app.models.user import Supplier


GOOGLE_MAP_HOSTS = {
    "google.com",
    "www.google.com",
    "maps.google.com",
    "maps.app.goo.gl",
    "goo.gl",
}
COORDINATE_PATTERNS = (
    re.compile(r"@(-?\d{1,2}(?:\.\d+)?),(-?\d{1,3}(?:\.\d+)?)"),
    re.compile(r"!3d(-?\d{1,2}(?:\.\d+)?).*?!4d(-?\d{1,3}(?:\.\d+)?)"),
)


def _validated_google_maps_url(value: str) -> str:
    url = value.strip()
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in GOOGLE_MAP_HOSTS:
        raise ValueError("Paste a valid HTTPS Google Maps shop link")
    return url


def _coordinate_pair(url: str) -> tuple[float, float] | None:
    for pattern in COORDINATE_PATTERNS:
        match = pattern.search(url)
        if not match:
            continue
        latitude, longitude = float(match.group(1)), float(match.group(2))
        if abs(latitude) <= 90 and abs(longitude) <= 180:
            return latitude, longitude
    return None


def _query_from_google_url(url: str) -> str | None:
    parsed = urlparse(url)
    query = parse_qs(parsed.query)
    for key in ("query", "q"):
        value = query.get(key, [None])[0]
        if value and not re.fullmatch(r"-?\d+(?:\.\d+)?,-?\d+(?:\.\d+)?", value):
            return value.strip()
    match = re.search(r"/maps/place/([^/]+)", parsed.path)
    if match:
        return unquote_plus(match.group(1)).strip()
    return None


async def _expand_google_maps_url(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host not in {"maps.app.goo.gl", "goo.gl"}:
        return url
    async with httpx.AsyncClient(
        follow_redirects=True,
        timeout=httpx.Timeout(8.0),
        headers={"User-Agent": "Yaar supplier onboarding/1.0"},
    ) as client:
        response = await client.get(url)
        response.raise_for_status()
    return _validated_google_maps_url(str(response.url))


def _address_parts(components: list[dict[str, Any]]) -> dict[str, str | None]:
    by_type: dict[str, dict[str, Any]] = {}
    for component in components:
        for component_type in component.get("types") or []:
            by_type.setdefault(component_type, component)

    def long_value(*types: str) -> str | None:
        for component_type in types:
            component = by_type.get(component_type)
            if component and component.get("longText"):
                return str(component["longText"])
        return None

    country = by_type.get("country") or {}
    return {
        "area": long_value("sublocality_level_2", "sublocality_level_1", "neighborhood"),
        "city": long_value("locality", "postal_town", "administrative_area_level_2"),
        "state": long_value("administrative_area_level_1"),
        "postal_code": long_value("postal_code"),
        "country_code": country.get("shortText"),
    }


async def resolve_google_maps_place(source_url: str) -> dict[str, Any]:
    validated_url = _validated_google_maps_url(source_url)
    try:
        expanded_url = await _expand_google_maps_url(validated_url)
    except httpx.HTTPError as error:
        raise ValueError("Google Maps could not open that link. Try the full shop link.") from error

    query = _query_from_google_url(expanded_url)
    coordinates = _coordinate_pair(expanded_url)
    if settings.google_places_api_key and query:
        body: dict[str, Any] = {
            "textQuery": query,
            "languageCode": "en",
            "regionCode": "IN",
            "maxResultCount": 1,
        }
        if coordinates:
            body["locationBias"] = {
                "circle": {
                    "center": {"latitude": coordinates[0], "longitude": coordinates[1]},
                    "radius": 5000.0,
                }
            }
        headers = {
            "Content-Type": "application/json",
            "X-Goog-Api-Key": settings.google_places_api_key,
            "X-Goog-FieldMask": (
                "places.id,places.displayName,places.formattedAddress,"
                "places.addressComponents,places.location,places.googleMapsUri"
            ),
        }
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
                response = await client.post(
                    "https://places.googleapis.com/v1/places:searchText",
                    json=body,
                    headers=headers,
                )
                response.raise_for_status()
            places = response.json().get("places") or []
        except (httpx.HTTPError, ValueError) as error:
            raise ValueError("Google Places could not verify this shop right now") from error
        if not places:
            raise ValueError("No Google business matched this link")
        place = places[0]
        location = place.get("location") or {}
        parts = _address_parts(place.get("addressComponents") or [])
        return {
            "provider": "google_places",
            "provider_place_id": place.get("id"),
            "source_url": validated_url,
            "maps_url": place.get("googleMapsUri") or expanded_url,
            "display_name": (place.get("displayName") or {}).get("text") or query,
            "formatted_address": place.get("formattedAddress"),
            **parts,
            "latitude": location.get("latitude"),
            "longitude": location.get("longitude"),
            "resolved_by": "places_api",
        }

    if not coordinates:
        raise ValueError(
            "This link needs Google Places lookup. Configure GOOGLE_PLACES_API_KEY or paste a full Maps link containing the shop pin."
        )
    return {
        "provider": "google_maps_url",
        "provider_place_id": None,
        "source_url": validated_url,
        "maps_url": expanded_url,
        "display_name": query,
        "formatted_address": None,
        "area": None,
        "city": None,
        "state": None,
        "postal_code": None,
        "country_code": None,
        "latitude": coordinates[0],
        "longitude": coordinates[1],
        "resolved_by": "url_coordinates",
    }


async def primary_supplier_place(session: AsyncSession, supplier_id: str) -> SupplierPlace | None:
    return (
        await session.execute(
            select(SupplierPlace).where(
                SupplierPlace.supplier_id == supplier_id,
                SupplierPlace.is_primary.is_(True),
            )
        )
    ).scalar_one_or_none()


def supplier_place_dict(place: SupplierPlace | None, supplier: Supplier) -> dict[str, Any] | None:
    if place:
        return {
            "id": place.id,
            "provider": place.provider,
            "provider_place_id": place.provider_place_id,
            "source_url": place.source_url,
            "maps_url": place.maps_url,
            "display_name": place.display_name,
            "formatted_address": place.formatted_address,
            "area": place.area,
            "city": place.city,
            "state": place.state,
            "postal_code": place.postal_code,
            "country_code": place.country_code,
            "latitude": place.latitude,
            "longitude": place.longitude,
            "service_radius_km": place.service_radius_km,
        }
    metadata = supplier.metadata_json or {}
    gps = metadata.get("gps") or {}
    try:
        latitude = float(gps["latitude"])
        longitude = float(gps["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    return {
        "id": None,
        "provider": "legacy",
        "provider_place_id": None,
        "source_url": None,
        "maps_url": f"https://www.google.com/maps/search/?api=1&query={latitude},{longitude}",
        "display_name": supplier.shop_name,
        "formatted_address": supplier.location,
        "area": None,
        "city": supplier.location,
        "state": None,
        "postal_code": None,
        "country_code": None,
        "latitude": latitude,
        "longitude": longitude,
        "service_radius_km": float(metadata.get("service_radius_km") or 50),
    }


def supplier_contact_place(supplier: Supplier) -> dict[str, str | None]:
    metadata = supplier.metadata_json or {}
    maps_url = metadata.get("shop_maps_url")
    gps = metadata.get("gps") or {}
    if not maps_url and gps.get("latitude") is not None and gps.get("longitude") is not None:
        maps_url = (
            "https://www.google.com/maps/search/?api=1&query="
            f"{gps['latitude']},{gps['longitude']}"
        )
    return {
        "maps_url": maps_url,
        "formatted_address": metadata.get("shop_address") or supplier.location,
    }


async def upsert_primary_supplier_place(
    session: AsyncSession,
    supplier: Supplier,
    payload: dict[str, Any] | None,
    gps: dict[str, float],
    service_radius_km: float,
    lookup_existing: bool = True,
) -> SupplierPlace:
    place = await primary_supplier_place(session, supplier.id) if lookup_existing else None
    if not place:
        place = SupplierPlace(supplier_id=supplier.id)
        session.add(place)
    latitude = float(gps["latitude"])
    longitude = float(gps["longitude"])
    if abs(latitude) > 90 or abs(longitude) > 180:
        raise ValueError("Supplier coordinates are outside the valid range")
    data = payload or {}
    source_url = data.get("source_url", place.source_url)
    maps_url = data.get("maps_url", place.maps_url)
    if source_url:
        source_url = _validated_google_maps_url(source_url)
    if maps_url:
        maps_url = _validated_google_maps_url(maps_url)
    place.provider = str(data.get("provider") or place.provider or "manual")
    place.provider_place_id = data.get("provider_place_id", place.provider_place_id)
    place.source_url = source_url
    place.maps_url = maps_url or f"https://www.google.com/maps/search/?api=1&query={latitude},{longitude}"
    place.display_name = data.get("display_name") or place.display_name or supplier.shop_name
    place.formatted_address = data.get("formatted_address") or place.formatted_address or supplier.location
    place.area = data.get("area", place.area)
    place.city = data.get("city") or place.city or supplier.location
    place.state = data.get("state", place.state)
    place.postal_code = data.get("postal_code", place.postal_code)
    place.country_code = data.get("country_code", place.country_code)
    place.latitude = latitude
    place.longitude = longitude
    place.service_radius_km = float(service_radius_km)
    place.is_primary = True
    place.is_active = supplier.is_active
    place.metadata_json = dict(place.metadata_json or {})
    supplier.location = place.city or supplier.location
    supplier.metadata_json = {
        **(supplier.metadata_json or {}),
        "gps": {"latitude": latitude, "longitude": longitude, **({"accuracy": gps["accuracy"]} if "accuracy" in gps else {})},
        "service_radius_km": service_radius_km,
        "shop_maps_url": place.maps_url,
        "shop_address": place.formatted_address,
        "shop_area": place.area,
        "shop_postal_code": place.postal_code,
    }
    return place
