import re
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agentic.adk_adapter import load_google_adk_agent_class
from app.agentic.spec_templates import MissingSpecPlan, ProductTemplate, get_product_spec_catalog, ProductSpecCatalog
from app.core.config import settings


class InquiryExtractionInput(BaseModel):
    raw_message: str = Field(min_length=1, max_length=4000)
    language: str = "auto"
    media_context: dict[str, Any] = Field(default_factory=dict)


class InquiryExtractionOutput(BaseModel):
    product_category: str | None = None
    product_key: str | None = None
    product_name: str | None = None
    structured_json: dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(ge=0, le=1)
    needs_human_review: bool = False
    reason: str


class MissingSpecPrompt(BaseModel):
    body: str
    button_text: str


class InquiryIntakePlan(BaseModel):
    extraction: InquiryExtractionOutput
    missing_spec_plan: MissingSpecPlan | None = None
    ready_to_route: bool
    next_prompt: MissingSpecPrompt | None = None


INQUIRY_EXTRACTOR_INSTRUCTION = """You are Yaar's industrial hardware inquiry extractor.

Extract only facts present in the buyer message. Never invent missing specifications.

Return strict JSON with:
- product_category
- product_key
- product_name
- structured_json
- confidence
- needs_human_review
- reason

Use product_key values from Yaar templates when clear, such as screws, bolts, nuts, washers, bearings, tools, pipes, fittings, electrical_items, sheets, bars_rods.

Do not promise stock, price, delivery, or supplier availability.
"""


class InquiryExtractorAgent:
    # Deterministic fallback extractor plus ADK factory for the future Gemini call.
    def __init__(self) -> None:
        self.catalog = get_product_spec_catalog()

    async def _get_catalog(self, session: AsyncSession | None = None) -> ProductSpecCatalog:
        if session:
            from app.agentic.research_agent import HardwareResearchAgent
            research = HardwareResearchAgent()
            templates = await research.get_all_specifications(session)
            return ProductSpecCatalog.from_templates(templates)
        return self.catalog

    async def build_intake_plan(self, request: InquiryExtractionInput, session: AsyncSession | None = None) -> InquiryIntakePlan:
        catalog = await self._get_catalog(session)
        extraction = await self.extract(request, session)
        template = catalog.identify(request.raw_message, extraction.product_key or extraction.product_name)
        missing_plan = catalog.plan_missing_specs(template, extraction.structured_json) if template else None
        return InquiryIntakePlan(
            extraction=extraction,
            missing_spec_plan=missing_plan,
            ready_to_route=bool(missing_plan and missing_plan.ready),
            next_prompt=self._build_missing_spec_prompt(missing_plan),
        )

    async def extract(self, request: InquiryExtractionInput, session: AsyncSession | None = None) -> InquiryExtractionOutput:
        raw = request.raw_message.strip()
        catalog = await self._get_catalog(session)
        template = catalog.identify(raw)
        structured: dict[str, Any] = {}
        if template:
            structured.update(self._extract_template_fields(raw, template))
            product_category = template.category_key
            product_key = template.product_key
            product_name = template.label
            confidence = 0.72
            reason = "Matched product template and extracted deterministic hints."
        else:
            product_category = None
            product_key = None
            product_name = None
            confidence = 0.25
            reason = "Could not match a product template deterministically."

        quantity = self._extract_quantity(raw)
        if quantity is not None:
            structured["quantity"] = quantity
        location = self._extract_location(raw)
        if location:
            structured["location"] = location
        urgency = self._extract_urgency(raw)
        if urgency:
            structured["urgency"] = urgency

        return InquiryExtractionOutput(
            product_category=product_category,
            product_key=product_key,
            product_name=product_name,
            structured_json=structured,
            confidence=confidence,
            needs_human_review=template is None,
            reason=reason,
        )

    def create_adk_agent(self):
        # Lazy factory so imports keep working until google-adk is installed in Docker.
        Agent = load_google_adk_agent_class()
        return Agent(
            name="yaar_inquiry_extractor",
            model=settings.gemini_model,
            instruction=INQUIRY_EXTRACTOR_INSTRUCTION,
            output_schema=InquiryExtractionOutput,
        )

    def _extract_template_fields(self, raw: str, template: ProductTemplate) -> dict[str, Any]:
        normalized = raw.lower()
        structured: dict[str, Any] = {}
        for field in template.fields:
            option = self._find_option(normalized, field.options)
            if option:
                structured[field.key] = option

        diameter, length = self._extract_size_pair(raw)
        if diameter and "diameter" in template.required_fields:
            structured.setdefault("diameter", diameter)
        if length and "length" in template.required_fields:
            structured.setdefault("length", length)
        if diameter and "size" in template.required_fields:
            structured.setdefault("size", diameter)
        return structured

    def _find_option(self, normalized: str, options: list[str]) -> str | None:
        for option in options:
            token = option.lower()
            compact = token.replace(" ", "")
            if re.search(rf"\b{re.escape(token)}\b", normalized) or compact in normalized.replace(" ", ""):
                return option
        aliases = {
            "ss": "SS304",
            "stainless steel": "SS304",
            "ms": "MS",
            "mild steel": "Mild Steel",
            "gi": "GI",
            "allen": "Allen",
            "hex": "Hex Head",
        }
        for alias, value in aliases.items():
            if alias in normalized and value in options:
                return value
        return None

    def _extract_size_pair(self, raw: str) -> tuple[str | None, str | None]:
        match = re.search(r"\b(M\d+(?:\.\d+)?)\s*[xX*]\s*(\d+\s*mm|\d+)\b", raw)
        if match:
            diameter = match.group(1).upper()
            length = match.group(2).replace(" ", "")
            if not length.lower().endswith("mm"):
                length = f"{length}mm"
            return diameter, length
        diameter = re.search(r"\bM\d+(?:\.\d+)?\b", raw, flags=re.IGNORECASE)
        length = re.search(r"\b\d+\s*mm\b", raw, flags=re.IGNORECASE)
        return (
            diameter.group(0).upper() if diameter else None,
            length.group(0).replace(" ", "") if length else None,
        )

    def _extract_quantity(self, raw: str) -> int | None:
        matches = list(re.finditer(r"\b(\d{1,7})\s*(pcs|pieces|piece|pc|qty|nos|number)?\b", raw, flags=re.IGNORECASE))
        for match in matches:
            if match.group(2):
                return int(match.group(1))
        for match in matches:
            value = int(match.group(1))
            # Avoid treating common sizes like M8 x 25 as quantity when no quantity word exists.
            if value >= 50:
                return value
        return None

    def _extract_location(self, raw: str) -> str | None:
        match = re.search(r"\bnear\s+([A-Za-z][A-Za-z ]{1,40})", raw, flags=re.IGNORECASE)
        if not match:
            return None
        location = match.group(1).strip().rstrip(".")
        return re.sub(r"\b(urgent|today|tomorrow|asap)\b.*$", "", location, flags=re.IGNORECASE).strip()

    def _extract_urgency(self, raw: str) -> str | None:
        normalized = raw.lower()
        if "urgent" in normalized or "today" in normalized:
            return "today"
        if "tomorrow" in normalized:
            return "tomorrow"
        return None

    def _build_missing_spec_prompt(self, missing_plan: MissingSpecPlan | None) -> MissingSpecPrompt | None:
        if not missing_plan or missing_plan.ready or not missing_plan.question:
            return None
        label = missing_plan.next_label or missing_plan.next_field or "Detail"
        return MissingSpecPrompt(
            body=f"I can route this faster if I know one more detail.\n\n{missing_plan.question}",
            button_text=label,
        )
