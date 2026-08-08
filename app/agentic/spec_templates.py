import re
from typing import Any

from pydantic import BaseModel, Field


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
    total_fields: int = 0
    ready: bool


def build_spec_prompt(plan: MissingSpecPlan | None) -> dict[str, Any] | None:
    """Serialize the shared buyer question used by every channel."""
    if not plan or plan.ready or not plan.next_field:
        return None

    total = max(plan.total_fields, len(plan.missing_fields), 1)
    answered = max(total - len(plan.missing_fields), 0)
    shared_options = [str(option)[:24] for option in plan.options]
    return {
        "field": plan.next_field,
        "label": plan.next_label or plan.next_field.replace("_", " ").title(),
        "question": plan.question or f"What {plan.next_field.replace('_', ' ')} do you need?",
        "options": shared_options,
        "input_type": "single_select" if shared_options else "text",
        "allow_custom": True,
        "progress": {
            "current": min(answered + 1, total),
            "total": total,
            "remaining": len(plan.missing_fields),
        },
    }


class ProductSpecCatalog:
    # Catalog-backed helper for product identification and required-field planning.
    def __init__(self, templates: list[ProductTemplate]) -> None:
        self._templates = templates

    @classmethod
    def from_templates(cls, templates: list[ProductTemplate]) -> "ProductSpecCatalog":
        return cls(templates)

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
        if next_field and not field:
            label = next_field.replace("_", " ").title()
            field = SpecField(
                key=next_field,
                label=label,
                question=f"What {label.lower()} do you need?",
                options=[]
            )
        return MissingSpecPlan(
            product_key=template.product_key,
            missing_fields=missing,
            next_field=next_field,
            next_label=field.label if field else None,
            question=field.question if field else None,
            options=field.options[:10] if field else [],
            total_fields=len(template.required_fields),
            ready=not missing,
        )

    def first_template(self, product_key: str) -> ProductTemplate | None:
        for template in self._templates:
            if template.product_key == product_key:
                return template
        return None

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
