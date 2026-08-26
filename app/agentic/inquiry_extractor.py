import re
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession
import structlog

from app.agentic.adk_adapter import load_google_adk_agent_class, is_live_agent_enabled, run_adk_agent
from app.agentic.spec_templates import MissingSpecPlan, ProductTemplate, ProductSpecCatalog
from app.core.config import settings
from app.services.fastener_catalog import FASTENER_PRODUCTS_BY_ID, identify_catalog_product_id

logger = structlog.get_logger(__name__)

FASTENER_PRODUCTS = {
    "rivets": ("Rivets", ("rivet", "rivets", "pop rivet", "blind rivet", "solid rivet")),
    "anchors": ("Anchors", ("anchor", "anchors", "anchor fastener", "wedge anchor", "sleeve anchor")),
    "studs": ("Studs", ("stud", "studs", "threaded stud", "stud bolt")),
    "threaded_rods": ("Threaded Rods", ("threaded rod", "threaded rods", "all thread rod")),
    "circlips": ("Circlips", ("circlip", "circlips", "retaining ring", "retaining rings")),
    "cotter_pins": ("Cotter Pins", ("cotter pin", "cotter pins", "split pin", "split pins")),
    "dowel_pins": ("Dowel Pins", ("dowel pin", "dowel pins")),
    "clevis_pins": ("Clevis Pins", ("clevis pin", "clevis pins")),
}


class InquiryExtractionInput(BaseModel):
    raw_message: str = Field(min_length=1, max_length=4000)
    language: str = "auto"
    media_context: dict[str, Any] = Field(default_factory=dict)


class InquiryExtractionOutput(BaseModel):
    product_category: str | None = None
    product_key: str | None = None
    catalog_product_id: str | None = None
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
    specification: ProductTemplate | None = None
    missing_spec_plan: MissingSpecPlan | None = None
    ready_to_route: bool
    next_prompt: MissingSpecPrompt | None = None


INQUIRY_EXTRACTOR_INSTRUCTION = """You are Yaar's industrial hardware inquiry extractor.

Extract only facts present in the buyer message. Never invent missing specifications.

Return strict JSON with:
- product_category
- product_key
- catalog_product_id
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
    def __init__(self, catalog: ProductSpecCatalog | None = None) -> None:
        self.catalog = catalog or ProductSpecCatalog.from_templates([])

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
        # A detailed catalog identity is stronger evidence than generic wording.
        # For example, "Allen bolt" belongs to socket-head screws even though the
        # buyer used the colloquial word "bolt".
        template = (
            catalog.first_template(extraction.product_key)
            if extraction.catalog_product_id and extraction.product_key
            else None
        ) or catalog.identify(request.raw_message, extraction.product_key or extraction.product_name)
        
        product_key = extraction.product_key
        if not product_key and extraction.product_name:
            product_key = re.sub(r"[^a-z0-9_]", "", extraction.product_name.lower().replace(" ", "_"))

        missing_plan = catalog.plan_missing_specs(template, extraction.structured_json) if template else None
        return InquiryIntakePlan(
            extraction=extraction,
            specification=template,
            missing_spec_plan=missing_plan,
            ready_to_route=bool(missing_plan and missing_plan.ready),
            next_prompt=self._build_missing_spec_prompt(missing_plan),
        )

    async def extract(self, request: InquiryExtractionInput, session: AsyncSession | None = None) -> InquiryExtractionOutput:
        raw = request.raw_message.strip()
        catalog = await self._get_catalog(session)
        catalog_product_id = identify_catalog_product_id(raw)
        catalog_product = FASTENER_PRODUCTS_BY_ID.get(catalog_product_id or "")
        catalog_product_key = catalog_product.get("specification_key") if catalog_product else None
        template = (
            catalog.first_template(catalog_product_key)
            if catalog_product_key
            else None
        ) or catalog.identify(raw)

        if self._is_mixed_nut_bolt_request(raw):
            structured = self._extract_common_fields(raw)
            diameter, _ = self._extract_size_pair(raw)
            if diameter:
                structured["diameter"] = diameter
            return InquiryExtractionOutput(
                product_category="fasteners",
                product_name="Nut and bolt set",
                structured_json=structured,
                confidence=0.98,
                needs_human_review=True,
                reason=(
                    "The request contains both nuts and bolts. It must be represented as "
                    "separate line items before supplier matching."
                ),
            )

        if is_live_agent_enabled():
            try:
                if template:
                    # Parameterized extraction instruction based on catalog template fields
                    instruction = (
                        f"You are Yaar's industrial hardware inquiry extractor.\n"
                        f"Extract facts present in the buyer message for the product: {template.label}.\n"
                        f"Extract the following specification fields into `structured_json`:\n"
                    )
                    for field in template.fields:
                        instruction += f"- {field.key}: {field.label}. {field.question} (Options: {field.options})\n"
                    
                    instruction += (
                        "\nReturn strict JSON matching the schema InquiryExtractionOutput. "
                        "Put the extracted specifications inside `structured_json`. "
                        "Fill product_category, product_key, and product_name fields exactly as: "
                        f"product_category='{template.category_key}', product_key='{template.product_key}', product_name='{template.label}'. "
                        "Omit every specification that is not explicitly present in the buyer's message. "
                        "Never use examples, defaults, likely values, or supplier catalog values to fill a missing field."
                    )
                else:
                    # General extraction instruction for new/unknown product
                    instruction = (
                        "You are Yaar's industrial hardware inquiry extractor.\n"
                        "Identify the product name (e.g. 'Hydraulic Jacks') and suggest a snake_case key (e.g. 'hydraulic_jacks') "
                        "for the product under `product_name` and `product_key`. "
                        "Classify rivets, anchors, studs, threaded rods, circlips, retaining rings, cotter pins, "
                        "split pins, dowel pins, and clevis pins under product_category='fasteners'.\n"
                        "Extract any specifications (like quantity, location, urgency, or other attributes) into `structured_json`.\n"
                        "Return strict JSON matching the schema InquiryExtractionOutput."
                    )

                Agent = load_google_adk_agent_class()
                agent = Agent(
                    name="yaar_inquiry_extractor",
                    model=settings.gemini_model,
                    instruction=instruction,
                    output_schema=InquiryExtractionOutput,
                )
                extracted_output = await run_adk_agent(agent, raw)
                if extracted_output:
                    extracted_output.catalog_product_id = catalog_product_id
                    if catalog_product:
                        definition = catalog_product
                        extracted_output.product_key = definition["specification_key"]
                        extracted_output.product_category = "fasteners"
                        extracted_output.product_name = definition["name"]
                    elif template:
                        extracted_output.product_key = template.product_key
                        extracted_output.product_category = template.category_key
                        extracted_output.product_name = template.label
                    fastener = self._identify_unknown_fastener(raw.lower())
                    if fastener and not template:
                        extracted_output.product_key = fastener[0]
                        extracted_output.product_name = fastener[1]
                        extracted_output.product_category = "fasteners"

                    # The language model may help classify the product, but it is
                    # not an authority for buyer facts. Rebuild specifications
                    # from evidence in the source text before completeness is
                    # evaluated by any channel.
                    proposed = dict(extracted_output.structured_json or {})
                    grounded = self._extract_grounded_fields(raw, template)
                    discarded = sorted(
                        key
                        for key, value in proposed.items()
                        if key not in grounded or grounded.get(key) != value
                    )
                    if discarded:
                        logger.warning(
                            "inquiry_extractor_discarded_ungrounded_fields",
                            fields=discarded,
                            catalog_product_id=catalog_product_id,
                        )
                        extracted_output.reason = (
                            f"{extracted_output.reason} Ungrounded AI fields were discarded: "
                            f"{', '.join(discarded)}."
                        ).strip()
                    extracted_output.structured_json = grounded
                    return extracted_output
            except Exception:
                pass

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

            normalized_raw = raw.lower()
            fastener = self._identify_unknown_fastener(normalized_raw)
            if fastener:
                product_key, product_name = fastener
                product_category = "fasteners"
                confidence = 0.7
                reason = (
                    f"Identified unknown fastener '{product_name}' for specification research."
                )

            buy_terms = ["need", "want", "require", "looking for", "source", "buy", "chahiye", "joiye", "joie"]
            found_buy_term = None
            for term in buy_terms:
                match = re.search(r'\b' + re.escape(term) + r'\b', normalized_raw)
                if match:
                    found_buy_term = term
                    break

            if found_buy_term and not product_key:
                idx = normalized_raw.find(found_buy_term)
                rem = raw[idx + len(found_buy_term):].strip()
                rem = re.sub(r"\bnear\s+.*$", "", rem, flags=re.IGNORECASE).strip()
                rem = re.sub(r"\b\d+\s*(pcs|pieces|piece|pc|qty|nos|number)?\b", "", rem, flags=re.IGNORECASE).strip()
                rem = re.sub(r"\bM\d+(?:\.\d+)?(?:\s*[xX*]\s*\d+\s*(?:mm)?)?\b", "", rem, flags=re.IGNORECASE).strip()
                rem = re.sub(r"\b\d+\s*mm\b", "", rem, flags=re.IGNORECASE).strip()
                rem = re.sub(r"\b(urgent|today|tomorrow|asap)\b", "", rem, flags=re.IGNORECASE).strip()
                rem = rem.strip(",.?!;:- ")

                if rem and len(rem) < 50:
                    product_name = rem.strip().title()
                    product_key = re.sub(r"[^a-z0-9_]", "", product_name.lower().replace(" ", "_"))
                    product_category = "imported"
                    confidence = 0.4
                    reason = f"Extracted product '{product_name}' deterministically using buy term '{found_buy_term}'."

        structured.update(self._extract_common_fields(raw))

        if catalog_product:
            product_category = "fasteners"
            product_key = catalog_product["specification_key"]
            product_name = catalog_product["name"]
            confidence = max(confidence, 0.9)
            reason = "Matched an explicitly named fastener catalog product."

        return InquiryExtractionOutput(
            product_category=product_category,
            product_key=product_key,
            catalog_product_id=catalog_product_id,
            product_name=product_name,
            structured_json=structured,
            confidence=confidence,
            needs_human_review=template is None,
            reason=reason,
        )

    def _identify_unknown_fastener(self, normalized_raw: str) -> tuple[str, str] | None:
        for product_key, (label, aliases) in FASTENER_PRODUCTS.items():
            for alias in aliases:
                if re.search(rf"\b{re.escape(alias)}\b", normalized_raw):
                    return product_key, label
        return None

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

            if "allen" in normalized:
                if field.key == "head_type" and "Socket Head" in field.options:
                    structured[field.key] = "Socket Head"
                if field.key == "drive_type" and "Hex Socket" in field.options:
                    structured[field.key] = "Hex Socket"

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
        matches = list(
            re.finditer(
                r"\b(\d{1,7})\s*(pcs|pieces|piece|pc|qty|nos|number|sets|set)?\b",
                raw,
                flags=re.IGNORECASE,
            )
        )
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

    def _extract_common_fields(self, raw: str) -> dict[str, Any]:
        structured: dict[str, Any] = {}
        quantity = self._extract_quantity(raw)
        if quantity is not None:
            structured["quantity"] = quantity
        location = self._extract_location(raw)
        if location:
            structured["location"] = location
        urgency = self._extract_urgency(raw)
        if urgency:
            structured["urgency"] = urgency
        return structured

    def _extract_grounded_fields(
        self,
        raw: str,
        template: ProductTemplate | None,
    ) -> dict[str, Any]:
        structured = self._extract_template_fields(raw, template) if template else {}
        structured.update(self._extract_common_fields(raw))
        return structured

    def _is_mixed_nut_bolt_request(self, raw: str) -> bool:
        normalized = raw.lower()
        return bool(
            re.search(r"\bnuts?\b", normalized)
            and re.search(r"\bbolts?\b", normalized)
        )

    def _build_missing_spec_prompt(self, missing_plan: MissingSpecPlan | None) -> MissingSpecPrompt | None:
        if not missing_plan or missing_plan.ready or not missing_plan.question:
            return None
        label = missing_plan.next_label or missing_plan.next_field or "Detail"
        return MissingSpecPrompt(
            body=missing_plan.question,
            button_text=label,
        )
