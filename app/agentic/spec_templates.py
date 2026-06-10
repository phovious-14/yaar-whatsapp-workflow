import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


TEMPLATE_PATH = Path(__file__).resolve().parents[1] / "data" / "product_spec_templates.json"


class SpecField(BaseModel):
    key: str
    label: str
    question: str
    options: list[str] = Field(default_factory=list)


class ProductTemplate(BaseModel):
    category_key: str
    product_key: str
    label: str
    aliases: list[str] = Field(default_factory=list)
    required_fields: list[str] = Field(default_factory=list)
    optional_fields: list[str] = Field(default_factory=list)
    fields: list[SpecField] = Field(default_factory=list)

    def field_by_key(self, key: str) -> SpecField | None:
        # Product templates are small, so linear lookup keeps this simple and readable.
        for field in self.fields:
            if field.key == key:
                return field
        return None


class MissingSpecPlan(BaseModel):
    product_key: str
    missing_fields: list[str]
    next_field: str | None = None
    next_label: str | None = None
    question: str | None = None
    options: list[str] = Field(default_factory=list)
    ready: bool


class ProductSpecCatalog:
    # Catalog-backed helper for product identification and required-field planning.
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data
        self._templates = self._load_templates(data)

    @classmethod
    def from_templates(cls, templates: list[ProductTemplate]) -> "ProductSpecCatalog":
        catalog = cls({"categories": {}})
        catalog._templates = templates
        return catalog

    def identify(self, text: str | None, product_hint: str | None = None) -> ProductTemplate | None:
        haystack = f"{product_hint or ''} {text or ''}".lower()
        if not haystack.strip():
            return None

        best: tuple[int, ProductTemplate] | None = None
        for template in self._templates:
            score = self._score_template(haystack, template)
            if score and (best is None or score > best[0]):
                best = (score, template)
        return best[1] if best else None

    def plan_missing_specs(self, template: ProductTemplate, structured_json: dict[str, Any]) -> MissingSpecPlan:
        missing = [
            key
            for key in template.required_fields
            if self._is_missing(structured_json.get(key))
        ]
        next_field = missing[0] if missing else None
        field = template.field_by_key(next_field) if next_field else None
        return MissingSpecPlan(
            product_key=template.product_key,
            missing_fields=missing,
            next_field=next_field,
            next_label=field.label if field else None,
            question=field.question if field else None,
            options=field.options[:10] if field else [],
            ready=not missing,
        )

    def first_template(self, product_key: str) -> ProductTemplate | None:
        for template in self._templates:
            if template.product_key == product_key:
                return template
        return None

    def _load_templates(self, data: dict[str, Any]) -> list[ProductTemplate]:
        templates: list[ProductTemplate] = []
        for category_key, category in data.get("categories", {}).items():
            for product_key, product in category.get("products", {}).items():
                templates.append(
                    ProductTemplate(
                        category_key=category_key,
                        product_key=product_key,
                        label=product["label"],
                        aliases=product.get("aliases", []),
                        required_fields=product.get("required_fields", []),
                        optional_fields=product.get("optional_fields", []),
                        fields=[SpecField.model_validate(field) for field in product.get("fields", [])],
                    )
                )
        return templates

    def _score_template(self, haystack: str, template: ProductTemplate) -> int:
        score = 0
        terms = [template.product_key, template.label, *template.aliases]
        for term in terms:
            normalized = term.lower().replace("_", " ").strip()
            if normalized and re.search(rf"\b{re.escape(normalized)}s?\b", haystack):
                score += 10 if normalized == template.product_key.replace("_", " ") else 6
        return score

    def _is_missing(self, value: Any) -> bool:
        return value is None or value == "" or value == [] or value == {} or str(value).lower() in {"unknown", "not specified"}


@lru_cache
def get_product_spec_catalog() -> ProductSpecCatalog:
    with TEMPLATE_PATH.open("r", encoding="utf-8") as handle:
        return ProductSpecCatalog(json.load(handle))
