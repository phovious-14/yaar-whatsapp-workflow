import re
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.agentic.adk_adapter import load_google_adk_agent_class, is_live_agent_enabled, run_adk_agent
from app.core.config import settings


class QuoteResponseType(StrEnum):
    quote = "quote"
    reject = "reject"
    no_stock = "no_stock"
    clarification = "clarification"
    unknown = "unknown"


class QuoteAvailability(StrEnum):
    in_stock = "in_stock"
    available = "available"
    made_to_order = "made_to_order"
    no_stock = "no_stock"
    unknown = "unknown"


class SupplierQuoteParseInput(BaseModel):
    inquiry_id: str = Field(min_length=1, max_length=80)
    supplier_id: str = Field(min_length=1, max_length=80)
    raw_reply: str = Field(min_length=1, max_length=4000)
    inquiry_context: dict[str, Any] = Field(default_factory=dict)
    language: str = "auto"


class SupplierQuoteParseOutput(BaseModel):
    response_type: QuoteResponseType
    price: float | None = Field(default=None, ge=0)
    currency: str = "INR"
    unit: str | None = None
    availability: QuoteAvailability = QuoteAvailability.unknown
    available_quantity: int | None = Field(default=None, ge=0)
    eta_text: str | None = None
    eta_hours: int | None = Field(default=None, ge=0)
    minimum_order_qty: int | None = Field(default=None, ge=0)
    notes: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    needs_clarification: bool = False


QUOTE_PARSER_INSTRUCTION = """You are Yaar's supplier quote parser.

Parse exactly one supplier WhatsApp reply for one Yaar inquiry.

Extract only facts present in the reply:
- response_type: quote, reject, no_stock, clarification, or unknown
- price
- currency
- unit
- availability
- available_quantity
- eta_text
- eta_hours
- minimum_order_qty
- notes
- missing_fields
- confidence
- needs_clarification

Rules:
- Do not invent stock, MOQ, ETA, or price.
- "today" means ETA text today, not delivery by Yaar.
- Yaar does not deliver goods; suppliers may state dispatch, pickup, or availability timing.
- If supplier rejects or says no stock, do not ask for price.
- If a quote has price but lacks stock/ETA/MOQ, mark those missing as needed.
- Return strict JSON matching SupplierQuoteParseOutput.
"""


class SupplierQuoteParserAgent:
    # Deterministic fallback parser plus ADK factory for future Gemini calls.
    async def parse(self, request: SupplierQuoteParseInput) -> SupplierQuoteParseOutput:
        raw = request.raw_reply.strip()
        normalized = raw.lower()

        if is_live_agent_enabled():
            try:
                adk_agent = self.create_adk_agent()
                parsed_output = await run_adk_agent(adk_agent, raw)
                if parsed_output:
                    return parsed_output
            except Exception:
                pass

        response_type = self._response_type(normalized)
        price = self._extract_price(normalized)
        unit = self._extract_unit(normalized)
        availability = self._extract_availability(normalized, response_type)
        available_quantity = self._extract_available_quantity(normalized)
        eta_text, eta_hours = self._extract_eta(normalized)
        minimum_order_qty = self._extract_moq(normalized)
        notes = self._clean_notes(raw)

        missing_fields = self._missing_fields(
            response_type=response_type,
            price=price,
            availability=availability,
            eta_text=eta_text,
            minimum_order_qty=minimum_order_qty,
        )
        confidence = self._confidence(response_type, price, missing_fields)

        return SupplierQuoteParseOutput(
            response_type=response_type,
            price=price,
            unit=unit,
            availability=availability,
            available_quantity=available_quantity,
            eta_text=eta_text,
            eta_hours=eta_hours,
            minimum_order_qty=minimum_order_qty,
            notes=notes,
            missing_fields=missing_fields,
            confidence=confidence,
            needs_clarification=bool(missing_fields),
        )

    def create_adk_agent(self):
        # Lazy factory so imports keep working until google-adk is installed in Docker.
        Agent = load_google_adk_agent_class()
        return Agent(
            name="yaar_supplier_quote_parser",
            model=settings.gemini_model,
            instruction=QUOTE_PARSER_INSTRUCTION,
            output_schema=SupplierQuoteParseOutput,
        )

    def _response_type(self, normalized: str) -> QuoteResponseType:
        if any(token in normalized for token in ["reject", "decline", "cannot quote", "can't quote", "not deal"]):
            return QuoteResponseType.reject
        if any(token in normalized for token in ["no stock", "out of stock", "not available", "stock nahi", "nathi"]):
            return QuoteResponseType.no_stock
        if "?" in normalized or any(token in normalized for token in ["which", "what size", "send photo", "spec"]):
            return QuoteResponseType.clarification
        if self._extract_price(normalized) is not None or any(
            token in normalized for token in ["ready", "available", "stock", "eta", "today", "tomorrow"]
        ):
            return QuoteResponseType.quote
        return QuoteResponseType.unknown

    def _extract_price(self, normalized: str) -> float | None:
        patterns = [
            r"(?:rs\.?|inr|rupees?)\s*(\d+(?:\.\d+)?)",
            r"(\d+(?:\.\d+)?)\s*(?:rs\.?|inr|rupees?)",
        ]
        for pattern in patterns:
            match = re.search(pattern, normalized)
            if match:
                return float(match.group(1))
        return None

    def _extract_unit(self, normalized: str) -> str | None:
        if any(token in normalized for token in ["/pc", "per pc", "per piece", "per pcs", "each"]):
            return "piece"
        if any(token in normalized for token in ["per kg", "/kg"]):
            return "kg"
        if any(token in normalized for token in ["per meter", "per metre", "/mtr", "per mtr"]):
            return "meter"
        return None

    def _extract_availability(self, normalized: str, response_type: QuoteResponseType) -> QuoteAvailability:
        if response_type == QuoteResponseType.no_stock:
            return QuoteAvailability.no_stock
        if any(token in normalized for token in ["ready stock", "in stock", "ready"]):
            return QuoteAvailability.in_stock
        if "made to order" in normalized or "make to order" in normalized:
            return QuoteAvailability.made_to_order
        if "available" in normalized or "stock" in normalized:
            return QuoteAvailability.available
        return QuoteAvailability.unknown

    def _extract_available_quantity(self, normalized: str) -> int | None:
        match = re.search(r"(\d{1,7})\s*(?:pcs|pieces|piece|nos|qty)\s*(?:available|ready|stock)", normalized)
        if match:
            return int(match.group(1))
        match = re.search(r"(?:available|ready|stock)\s*(\d{1,7})\s*(?:pcs|pieces|piece|nos)?", normalized)
        return int(match.group(1)) if match else None

    def _extract_eta(self, normalized: str) -> tuple[str | None, int | None]:
        if "today" in normalized:
            return "today", 0
        if "tomorrow" in normalized:
            return "tomorrow", 24
        hour_match = re.search(r"(\d{1,3})\s*(?:h|hr|hrs|hour|hours)", normalized)
        if hour_match:
            hours = int(hour_match.group(1))
            return f"{hours} hours", hours
        minute_match = re.search(r"(\d{1,4})\s*(?:min|mins|minute|minutes)", normalized)
        if minute_match:
            minutes = int(minute_match.group(1))
            return f"{minutes} minutes", max(1, round(minutes / 60))
        return None, None

    def _extract_moq(self, normalized: str) -> int | None:
        match = re.search(r"(?:moq|min(?:imum)?(?: order)?(?: qty)?)\s*(\d{1,7})", normalized)
        if match:
            return int(match.group(1))
        match = re.search(r"(\d{1,7})\s*(?:pcs|pieces|piece|nos)\s*(?:minimum|moq)", normalized)
        return int(match.group(1)) if match else None

    def _missing_fields(
        self,
        response_type: QuoteResponseType,
        price: float | None,
        availability: QuoteAvailability,
        eta_text: str | None,
        minimum_order_qty: int | None,
    ) -> list[str]:
        if response_type in {QuoteResponseType.reject, QuoteResponseType.no_stock}:
            return []
        if response_type in {QuoteResponseType.clarification, QuoteResponseType.unknown}:
            return ["price", "stock", "eta"]

        missing: list[str] = []
        if price is None:
            missing.append("price")
        if availability == QuoteAvailability.unknown:
            missing.append("stock")
        if eta_text is None:
            missing.append("eta")
        if minimum_order_qty is None:
            missing.append("moq")
        return missing

    def _confidence(self, response_type: QuoteResponseType, price: float | None, missing_fields: list[str]) -> float:
        if response_type in {QuoteResponseType.reject, QuoteResponseType.no_stock}:
            return 0.9
        if response_type == QuoteResponseType.unknown:
            return 0.25
        confidence = 0.55
        if price is not None:
            confidence += 0.25
        confidence -= min(len(missing_fields) * 0.06, 0.24)
        return round(max(0.2, min(confidence, 0.95)), 2)

    def _clean_notes(self, raw: str) -> str | None:
        note = " ".join(raw.split())
        return note[:500] if note else None
