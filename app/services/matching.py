from dataclasses import dataclass
from math import asin, cos, radians, sin, sqrt

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.product import SupplierCategory
from app.models.user import Supplier


@dataclass(frozen=True)
class SupplierMatch:
    supplier: Supplier
    score: float
    reasons: list[str]


class SupplierMatchingService:
    async def match(self, session: AsyncSession, inquiry_fields: dict, limit: int | None = None) -> list[SupplierMatch]:
        # Start with deterministic category/material/location filtering for local testing.
        product_type = (inquiry_fields.get("product_type") or "").lower()
        material = (inquiry_fields.get("material") or "").lower()
        location = (inquiry_fields.get("location") or "").lower()
        has_gps = inquiry_fields.get("latitude") is not None and inquiry_fields.get("longitude") is not None

        stmt: Select = (
            select(Supplier)
            .join(SupplierCategory, SupplierCategory.supplier_id == Supplier.id)
            .where(Supplier.status == "active")
        )
        if product_type:
            stmt = stmt.where(SupplierCategory.category.ilike(f"%{product_type}%"))
        if material:
            stmt = stmt.where((SupplierCategory.material.is_(None)) | SupplierCategory.material.ilike(f"%{material}%"))
        if location and not has_gps:
            stmt = stmt.where((Supplier.location.is_(None)) | Supplier.location.ilike(f"%{location}%"))

        rows = (await session.execute(stmt.limit(limit or settings.supplier_fanout_limit * 3))).scalars().all()
        # Score more rows than needed, then keep the best fanout set.
        matches = [self._score_supplier(supplier, inquiry_fields) for supplier in rows]
        matches.sort(key=lambda item: item.score, reverse=True)
        return matches[: limit or settings.supplier_fanout_limit]

    def _score_supplier(self, supplier: Supplier, inquiry_fields: dict) -> SupplierMatch:
        # Scoring blends quality, speed, verification, and location signals.
        score = 0.35 + supplier.fulfillment_score * 0.35 + min(supplier.rating, 5) / 5 * 0.15
        reasons = ["category match"]

        if supplier.is_verified:
            score += 0.05
            reasons.append("verified")
        if supplier.average_response_minutes is not None and supplier.average_response_minutes <= 30:
            score += 0.06
            reasons.append("fast responder")
        if supplier.location and inquiry_fields.get("location") and supplier.location.lower() in inquiry_fields["location"].lower():
            score += 0.04
            reasons.append("local")
        distance_km = self._distance_km(
            inquiry_fields.get("latitude"),
            inquiry_fields.get("longitude"),
            supplier.latitude,
            supplier.longitude,
        )
        if distance_km is not None:
            if supplier.service_radius_km is None or distance_km <= supplier.service_radius_km:
                score += 0.1
                reasons.append(f"{round(distance_km, 1)} km away")
            else:
                score -= 0.08
                reasons.append(f"outside radius: {round(distance_km, 1)} km")

        return SupplierMatch(supplier=supplier, score=round(min(score, 1), 4), reasons=reasons)

    def _distance_km(
        self,
        lat1: float | None,
        lon1: float | None,
        lat2: float | None,
        lon2: float | None,
    ) -> float | None:
        # Haversine distance is enough for local supplier ranking.
        if None in {lat1, lon1, lat2, lon2}:
            return None
        radius_km = 6371
        d_lat = radians(lat2 - lat1)
        d_lon = radians(lon2 - lon1)
        a = sin(d_lat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(d_lon / 2) ** 2
        return 2 * radius_km * asin(sqrt(a))
