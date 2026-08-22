import re
from typing import Any

from pydantic import BaseModel, Field


ALL_TOKENS = {"all", "any", "*", "everything", "all_products", "all_categories"}


class SupplierCandidate(BaseModel):
    # Compact supplier shape used by the agent before DB-backed matching is connected.
    supplier_id: str
    user_id: str | None = None
    shop_name: str
    phone: str | None = None
    location: str | None = None
    categories: list[str] = Field(default_factory=list)
    products: list[str] = Field(default_factory=list)
    product_keys: list[str] = Field(default_factory=list)
    capabilities_by_product: dict[str, dict[str, list[str]]] = Field(default_factory=dict)
    materials: list[str] = Field(default_factory=list)
    cities_served: list[str] = Field(default_factory=list)
    distance_km: float | None = Field(default=None, ge=0)
    service_radius_km: float | None = Field(default=None, ge=1, le=500)
    response_score: float = Field(default=0.0, ge=0.0, le=1.0)
    quote_quality_score: float = Field(default=0.0, ge=0.0, le=1.0)
    conversion_score: float = Field(default=0.0, ge=0.0, le=1.0)
    is_active: bool = True


class SupplierMatchInput(BaseModel):
    product_category: str | None = None
    product_key: str | None = None
    structured_json: dict[str, Any] = Field(default_factory=dict)
    location: str | None = None
    limit: int = Field(default=8, ge=1, le=8)


class SupplierMatch(BaseModel):
    supplier_id: str
    shop_name: str
    phone: str | None = None
    score: float = Field(ge=0.0, le=1.0)
    reasons: list[str] = Field(default_factory=list)


class SupplierMatchResult(BaseModel):
    matches: list[SupplierMatch]
    total_candidates: int
    unmatched_reason: str | None = None


class SupplierMatcher:
    # Pure scorer for local tests and future DB-backed routing tools.
    def find_matches(self, request: SupplierMatchInput, suppliers: list[SupplierCandidate]) -> SupplierMatchResult:
        active_suppliers = [supplier for supplier in suppliers if supplier.is_active]
        scored = [
            match
            for supplier in active_suppliers
            if (match := self._score_supplier(request, supplier)) is not None
        ]
        scored.sort(key=lambda match: match.score, reverse=True)
        matches = scored[: request.limit]
        return SupplierMatchResult(
            matches=matches,
            total_candidates=len(active_suppliers),
            unmatched_reason=None if matches else "No active supplier matched category/product constraints.",
        )

    def _score_supplier(self, request: SupplierMatchInput, supplier: SupplierCandidate) -> SupplierMatch | None:
        score = 0.0
        reasons: list[str] = []

        category_score = self._match_list(request.product_category, supplier.categories)
        product_score = self._match_list(
            request.product_key,
            supplier.product_keys or supplier.products,
        )
        if request.product_category and category_score == 0:
            return None
        if request.product_key and product_score == 0:
            return None

        if category_score:
            score += 0.22 * category_score
            reasons.append("category match" if category_score == 1 else "all-category supplier")
        if product_score:
            score += 0.28 * product_score
            reasons.append("product match" if product_score == 1 else "all-product supplier")

        capability_score = self._capability_score(request, supplier)
        if capability_score is None:
            return None
        if capability_score:
            score += min(0.18, capability_score * 0.04)
            reasons.append("requested specifications supported")

        material = self._first_value(request.structured_json, "material", "grade", "material_grade")
        material_score = self._match_list(material, supplier.materials)
        if material and material_score:
            score += 0.16 * material_score
            reasons.append("material match" if material_score == 1 else "all-material supplier")

        location = request.location or self._first_value(request.structured_json, "location")
        location_score = self._location_score(location, supplier)
        if location_score:
            score += 0.14 * location_score
            if supplier.distance_km is not None:
                reasons.append(f"{supplier.distance_km:.1f} km from delivery point")
            else:
                reasons.append("serves buyer location")

        operational_score = (
            supplier.response_score * 0.06
            + supplier.quote_quality_score * 0.05
            + supplier.conversion_score * 0.03
        )
        score += operational_score
        if operational_score:
            reasons.append("historical reliability")

        if score <= 0:
            return None

        return SupplierMatch(
            supplier_id=supplier.supplier_id,
            shop_name=supplier.shop_name,
            phone=supplier.phone,
            score=round(min(score, 1.0), 4),
            reasons=reasons,
        )

    def _capability_score(
        self,
        request: SupplierMatchInput,
        supplier: SupplierCandidate,
    ) -> float | None:
        if not request.product_key:
            return 0.0
        constraints = supplier.capabilities_by_product.get(request.product_key) or {}
        if not constraints:
            return 0.0
        ignored = {
            "product",
            "product_key",
            "product_name",
            "category",
            "location",
            "quantity",
            "urgency",
        }
        matched = 0
        for field_key, allowed_values in constraints.items():
            requested = request.structured_json.get(field_key)
            if field_key in ignored or requested in (None, "", [], {}):
                continue
            requested_values = requested if isinstance(requested, list) else [requested]
            if not any(
                self._capability_value_matches(str(value), allowed_values)
                for value in requested_values
            ):
                return None
            matched += 1
        return float(matched)

    def _capability_value_matches(self, requested: str, allowed_values: list[str]) -> bool:
        requested_norm = self._normalize(requested)
        for allowed in allowed_values:
            allowed_norm = self._normalize(allowed)
            if allowed_norm in ALL_TOKENS or self._match_list(requested, [allowed]):
                return True
            if self._matches_numeric_range(requested, allowed):
                return True
        return False

    def _matches_numeric_range(self, requested: str, allowed: str) -> bool:
        if not re.search(r"(?:-|\bto\b|\u2013|\u2014)", allowed, re.IGNORECASE):
            return False
        requested_numbers = re.findall(r"\d+(?:\.\d+)?", requested)
        range_numbers = re.findall(r"\d+(?:\.\d+)?", allowed)
        if len(requested_numbers) != 1 or len(range_numbers) < 2:
            return False
        value = float(requested_numbers[0])
        lower, upper = float(range_numbers[0]), float(range_numbers[1])
        return min(lower, upper) <= value <= max(lower, upper)

    def _match_list(self, requested: str | None, supplier_values: list[str]) -> float:
        if not requested:
            return 0.0
        normalized_values = {self._normalize(value) for value in supplier_values}
        if normalized_values & ALL_TOKENS:
            return 0.85
        requested_norm = self._normalize(requested)
        if requested_norm in normalized_values:
            return 1.0
        requested_tokens = set(requested_norm.split())
        for value in normalized_values:
            value_tokens = set(value.split())
            if requested_tokens and (requested_tokens <= value_tokens or value_tokens <= requested_tokens):
                return 0.92
        return 0.0

    def _location_score(self, requested: str | None, supplier: SupplierCandidate) -> float:
        if supplier.distance_km is not None:
            radius = supplier.service_radius_km or 50.0
            return max(0.15, 1.0 - (supplier.distance_km / radius))
        if not requested:
            return 0.0
        requested_norm = self._normalize(requested)
        if requested_norm == self._normalize(supplier.location):
            return 1.0
        served = {self._normalize(city) for city in supplier.cities_served}
        if requested_norm in served:
            return 0.75
        return 0.0

    def _first_value(self, structured_json: dict[str, Any], *keys: str) -> str | None:
        for key in keys:
            value = structured_json.get(key)
            if value not in (None, "", [], {}):
                return str(value)
        return None

    def _normalize(self, value: str | None) -> str:
        normalized = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower())
        tokens = [self._singularize(token) for token in normalized.split()]
        return " ".join(tokens)

    def _singularize(self, token: str) -> str:
        if len(token) > 4 and token.endswith("ies"):
            return f"{token[:-3]}y"
        if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
            return token[:-1]
        return token
