import math
from typing import Any

import httpx

from app.core.config import settings


GOOGLE_PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
GOOGLE_PLACES_FIELD_MASK = (
    "places.id,places.displayName,places.formattedAddress,places.location,"
    "places.googleMapsUri,places.nationalPhoneNumber,places.internationalPhoneNumber,"
    "places.businessStatus"
)
ACTIVE_BUSINESS_STATUSES = {None, "OPERATIONAL"}


def _distance_km(latitude_a: float, longitude_a: float, latitude_b: float, longitude_b: float) -> float:
    earth_radius_km = 6371.0088
    lat_a, lat_b = math.radians(latitude_a), math.radians(latitude_b)
    delta_lat = math.radians(latitude_b - latitude_a)
    delta_lng = math.radians(longitude_b - longitude_a)
    haversine = (
        math.sin(delta_lat / 2) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lng / 2) ** 2
    )
    return earth_radius_km * 2 * math.atan2(math.sqrt(haversine), math.sqrt(1 - haversine))


async def discover_supplier_places(
    *,
    latitude: float,
    longitude: float,
    radius_km: float,
    query: str,
    max_results: int,
) -> dict[str, Any]:
    if not settings.google_places_api_key:
        raise ValueError("GOOGLE_PLACES_API_KEY is not configured")

    body = {
        "textQuery": query,
        "languageCode": "en",
        "regionCode": "IN",
        "maxResultCount": max_results,
        "locationBias": {
            "circle": {
                "center": {"latitude": latitude, "longitude": longitude},
                "radius": radius_km * 1000,
            }
        },
    }
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": settings.google_places_api_key,
        "X-Goog-FieldMask": GOOGLE_PLACES_FIELD_MASK,
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(12.0)) as client:
            response = await client.post(GOOGLE_PLACES_SEARCH_URL, json=body, headers=headers)
            response.raise_for_status()
        places = response.json().get("places") or []
    except (httpx.HTTPError, ValueError) as error:
        raise ValueError("Google Places supplier search is temporarily unavailable") from error

    results: list[dict[str, Any]] = []
    seen_place_ids: set[str] = set()
    for place in places:
        place_id = str(place.get("id") or "").strip()
        if not place_id or place_id in seen_place_ids:
            continue
        if place.get("businessStatus") not in ACTIVE_BUSINESS_STATUSES:
            continue
        location = place.get("location") or {}
        place_latitude = location.get("latitude")
        place_longitude = location.get("longitude")
        if place_latitude is None or place_longitude is None:
            continue
        distance = _distance_km(latitude, longitude, float(place_latitude), float(place_longitude))
        # Text Search applies a location bias, not a hard circle. Enforce the admin's radius here.
        if distance > radius_km:
            continue
        seen_place_ids.add(place_id)
        results.append(
            {
                "place_id": place_id,
                "supplier_name": (place.get("displayName") or {}).get("text") or "Unnamed business",
                "phone_number": place.get("internationalPhoneNumber") or place.get("nationalPhoneNumber"),
                "formatted_address": place.get("formattedAddress"),
                "location_link": place.get("googleMapsUri"),
                "latitude": float(place_latitude),
                "longitude": float(place_longitude),
                "distance_km": round(distance, 2),
                "business_status": place.get("businessStatus"),
            }
        )

    results.sort(key=lambda item: item["distance_km"])
    return {
        "items": results,
        "count": len(results),
        "phone_count": sum(1 for item in results if item["phone_number"]),
        "provider": "google_places",
        "temporary": True,
        "export_policy": "place_ids_only",
    }
