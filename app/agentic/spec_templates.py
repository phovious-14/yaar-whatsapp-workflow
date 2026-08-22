import re
from typing import Any

from pydantic import BaseModel, Field, model_validator


class SpecField(BaseModel):
    key: str
    label: str
    question: str
    options: list[str] = Field(default_factory=list)
    requirement_level: str = "required"
    input_type: str = "text"
    unit_type: str | None = None
    aliases: dict[str, str] = Field(default_factory=dict)
    validation: dict[str, Any] = Field(default_factory=dict)
    condition: dict[str, Any] = Field(default_factory=dict)
    allow_custom: bool = True
    allow_unknown: bool = False
    asked_from: str = "buyer"
    is_active: bool = True


class ProductTemplate(BaseModel):
    category_key: str
    product_key: str
    label: str
    aliases: list[str] = Field(default_factory=list)
    required_fields: list[str] = Field(default_factory=list)
    optional_fields: list[str] = Field(default_factory=list)
    fields: list[SpecField] = Field(default_factory=list)
    schema_version: int = 1
    schema_status: str = "published"

    @model_validator(mode="after")
    def align_legacy_requirement_lists(self) -> "ProductTemplate":
        required = set(self.required_fields)
        optional = set(self.optional_fields)
        for field in self.fields:
            if field.options and field.input_type == "text":
                field.input_type = "single_select"
            if field.key in optional:
                field.requirement_level = "optional"
            elif field.key in required and field.requirement_level == "optional":
                field.requirement_level = "required"
        return self

    def field_by_key(self, key: str) -> SpecField | None:
        # Product templates are small, so linear lookup keeps this simple and readable.
        for field in self.fields:
            if field.key == key:
                return field
        return None

    def snapshot(self) -> dict[str, Any]:
        return self.model_dump(mode="json")

    @classmethod
    def from_snapshot(cls, value: dict[str, Any] | None) -> "ProductTemplate | None":
        if not value:
            return None
        try:
            return cls.model_validate(value)
        except (TypeError, ValueError):
            return None


class MissingSpecPlan(BaseModel):
    product_key: str
    missing_fields: list[str]
    next_field: str | None = None
    next_label: str | None = None
    question: str | None = None
    options: list[str] = Field(default_factory=list)
    input_type: str = "text"
    unit_type: str | None = None
    allow_custom: bool = True
    allow_unknown: bool = False
    total_fields: int = 0
    ready: bool


def build_spec_prompt(plan: MissingSpecPlan | None) -> dict[str, Any] | None:
    """Serialize the shared buyer question used by every channel."""
    if not plan or plan.ready or not plan.next_field:
        return None

    total = max(plan.total_fields, len(plan.missing_fields), 1)
    answered = max(total - len(plan.missing_fields), 0)
    shared_options = [str(option) for option in plan.options]
    return {
        "field": plan.next_field,
        "label": plan.next_label or plan.next_field.replace("_", " ").title(),
        "question": plan.question or f"What {plan.next_field.replace('_', ' ')} do you need?",
        "options": shared_options,
        "input_type": plan.input_type or ("single_select" if shared_options else "text"),
        "unit_type": plan.unit_type,
        "allow_custom": plan.allow_custom,
        "allow_unknown": plan.allow_unknown,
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
        required_fields = [
            field.key
            for field in template.fields
            if field.is_active
            and field.asked_from in {"buyer", "both"}
            and self._is_required(field, structured_json)
        ]
        if not required_fields:
            required_fields = list(template.required_fields)
        missing = [
            key
            for key in required_fields
            if self._is_field_missing(template.field_by_key(key), structured_json.get(key))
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
            options=list(field.options) if field else [],
            input_type=field.input_type if field else "text",
            unit_type=field.unit_type if field else None,
            allow_custom=field.allow_custom if field else True,
            allow_unknown=field.allow_unknown if field else False,
            total_fields=len(required_fields),
            ready=not missing,
        )

    def validate_answer(self, template: ProductTemplate, field_key: str, value: Any) -> Any:
        field = template.field_by_key(field_key)
        if not field:
            raise ValueError("This specification field is not part of the published product schema.")
        text = str(value).strip()
        if text.lower() in {"unknown", "not sure", "not specified"}:
            if field.allow_unknown:
                return "Not sure"
            raise ValueError(f"Please provide {field.label.lower()}; 'not sure' is not accepted for this field.")
        if self._is_missing(value):
            raise ValueError(f"{field.label} is required.")
        if field.input_type == "multi_select":
            selected = (
                [str(item).strip() for item in value]
                if isinstance(value, (list, tuple, set))
                else [item.strip() for item in re.split(r"[,|]+", text)]
            )
            selected = [item for item in selected if item]
            if not selected:
                raise ValueError(f"{field.label} is required.")
            if field.options and not field.allow_custom:
                canonical = {item.casefold(): item for item in field.options}
                invalid = [item for item in selected if item.casefold() not in canonical]
                if invalid:
                    raise ValueError(f"Choose only approved values for {field.label}.")
                selected = [canonical[item.casefold()] for item in selected]
            return list(dict.fromkeys(selected))
        if field.options and not field.allow_custom:
            option = next((item for item in field.options if item.casefold() == text.casefold()), None)
            if not option:
                raise ValueError(f"Choose one of the approved values for {field.label}.")
            value = option
            text = option
        validation = field.validation or {}
        if validation.get("regex") and not re.fullmatch(str(validation["regex"]), text):
            raise ValueError(validation.get("message") or f"Enter a valid {field.label.lower()}.")
        if field.input_type == "number":
            try:
                numeric = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{field.label} must be a number.") from exc
            if validation.get("min") is not None and numeric < float(validation["min"]):
                raise ValueError(f"{field.label} must be at least {validation['min']}.")
            if validation.get("max") is not None and numeric > float(validation["max"]):
                raise ValueError(f"{field.label} must be at most {validation['max']}.")
            return int(numeric) if numeric.is_integer() else numeric
        return value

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
        return value is None or value == "" or value == [] or value == {} or str(value).strip().lower() in {"unknown", "not sure", "not specified"}

    def _is_field_missing(self, field: SpecField | None, value: Any) -> bool:
        if field and field.allow_unknown and str(value).strip().lower() in {"unknown", "not sure", "not specified"}:
            return False
        return self._is_missing(value)

    def _is_required(self, field: SpecField, values: dict[str, Any]) -> bool:
        if field.requirement_level == "required":
            return True
        if field.requirement_level != "conditional":
            return False
        condition = field.condition or {}
        source_value = values.get(str(condition.get("field") or ""))
        operator = condition.get("operator", "equals")
        expected = condition.get("value")
        choices = condition.get("values") or ([] if expected is None else [expected])
        normalized = str(source_value).casefold() if source_value is not None else None
        normalized_choices = {str(item).casefold() for item in choices}
        if operator == "present":
            return not self._is_missing(source_value)
        if operator == "not_present":
            return self._is_missing(source_value)
        if operator in {"in", "equals"}:
            return normalized in normalized_choices
        if operator in {"not_in", "not_equals"}:
            return normalized not in normalized_choices
        return False
