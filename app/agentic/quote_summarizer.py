from typing import Any

from pydantic import BaseModel, Field

from app.agentic.adk_adapter import load_google_adk_agent_class, is_live_agent_enabled, run_adk_agent
from app.agentic.quote_parser import QuoteAvailability, QuoteResponseType
from app.core.config import settings


class ParsedSupplierQuote(BaseModel):
    # Summary input mirrors parsed quotes without requiring database rows.
    quote_id: str
    supplier_id: str
    supplier_label: str | None = None
    response_type: QuoteResponseType = QuoteResponseType.quote
    price: float | None = Field(default=None, ge=0)
    price_basis: str | None = None
    currency: str = "INR"
    unit: str | None = None
    availability: QuoteAvailability = QuoteAvailability.unknown
    available_quantity: int | None = Field(default=None, ge=0)
    eta_text: str | None = None
    eta_hours: int | None = Field(default=None, ge=0)
    minimum_order_qty: int | None = Field(default=None, ge=0)
    notes: str | None = None
    confidence: float = Field(default=0.0, ge=0, le=1)


class BuyerQuoteOption(BaseModel):
    option_number: int
    quote_id: str
    supplier_label: str
    price_text: str
    stock_text: str
    eta_text: str
    moq_text: str
    score: float = Field(ge=0, le=1)
    flags: list[str] = Field(default_factory=list)


class BuyerQuoteSummaryInput(BaseModel):
    inquiry_id: str = Field(min_length=1, max_length=80)
    product_label: str | None = None
    quotes: list[ParsedSupplierQuote] = Field(default_factory=list)
    include_supplier_identity: bool = False
    max_options: int = Field(default=4, ge=1, le=8)


class BuyerQuoteSummaryOutput(BaseModel):
    inquiry_id: str
    product_label: str | None = None
    options: list[BuyerQuoteOption]
    cheapest_option_number: int | None = None
    fastest_option_number: int | None = None
    available_options_count: int = 0
    rejected_count: int = 0
    no_stock_count: int = 0
    summary_text: str
    needs_more_quotes: bool = False


QUOTE_SUMMARIZER_INSTRUCTION = """You are Yaar's buyer quote summarizer.

Summarize supplier quotes into a short WhatsApp-friendly buyer comparison.

Rules:
- Do not invent price, stock, ETA, or supplier identity.
- If supplier identity is hidden, use Option 1, Option 2, etc.
- Highlight cheapest and fastest options when known.
- Include stock, ETA, and MOQ status for each option.
- Do not mention delivery by Yaar.
- Keep the summary practical and decision-oriented.
"""


class BuyerQuoteSummarizerAgent:
    # Deterministic summarizer plus ADK factory for future natural language polishing.
    async def summarize(self, request: BuyerQuoteSummaryInput) -> BuyerQuoteSummaryOutput:
        if is_live_agent_enabled():
            try:
                adk_agent = self.create_adk_agent()
                # Run the summarizer agent by passing a description of the input quotes.
                summary_prompt = f"Inquiry ID: {request.inquiry_id}\nProduct: {request.product_label or 'unknown'}\nQuotes:\n"
                for idx, q in enumerate(request.quotes, start=1):
                    summary_prompt += f"{idx}. Supplier: {q.supplier_label or 'unknown'}, Price: {q.price} {q.currency}, Availability: {q.availability}, ETA: {q.eta_text}, MOQ: {q.minimum_order_qty}, Notes: {q.notes}\n"
                
                summarized_output = await run_adk_agent(adk_agent, summary_prompt)
                if summarized_output:
                    return summarized_output
            except Exception:
                pass

        usable_quotes = [quote for quote in request.quotes if quote.response_type == QuoteResponseType.quote]
        rejected_count = sum(1 for quote in request.quotes if quote.response_type == QuoteResponseType.reject)
        no_stock_count = sum(1 for quote in request.quotes if quote.response_type == QuoteResponseType.no_stock)

        prices_comparable = self._prices_comparable(usable_quotes)
        ranked_quotes = sorted(
            usable_quotes,
            key=self._sort_key if prices_comparable else self._non_price_sort_key,
        )
        options = [
            self._build_option(index, quote, request.include_supplier_identity)
            for index, quote in enumerate(ranked_quotes[: request.max_options], start=1)
        ]

        cheapest_option = (
            self._find_cheapest(options, ranked_quotes[: request.max_options])
            if prices_comparable
            else None
        )
        fastest_option = self._find_fastest(options, ranked_quotes[: request.max_options])
        available_count = sum(1 for quote in ranked_quotes if quote.availability in {QuoteAvailability.in_stock, QuoteAvailability.available})

        summary_text = self._build_summary_text(
            inquiry_id=request.inquiry_id,
            product_label=request.product_label,
            options=options,
            cheapest_option_number=cheapest_option,
            fastest_option_number=fastest_option,
            rejected_count=rejected_count,
            no_stock_count=no_stock_count,
        )

        return BuyerQuoteSummaryOutput(
            inquiry_id=request.inquiry_id,
            product_label=request.product_label,
            options=options,
            cheapest_option_number=cheapest_option,
            fastest_option_number=fastest_option,
            available_options_count=available_count,
            rejected_count=rejected_count,
            no_stock_count=no_stock_count,
            summary_text=summary_text,
            needs_more_quotes=len(options) == 0,
        )

    def create_adk_agent(self):
        # Lazy factory so imports keep working until google-adk is installed in Docker.
        Agent = load_google_adk_agent_class()
        return Agent(
            name="yaar_buyer_quote_summarizer",
            model=settings.gemini_model,
            instruction=QUOTE_SUMMARIZER_INSTRUCTION,
            output_schema=BuyerQuoteSummaryOutput,
        )

    def _build_option(self, option_number: int, quote: ParsedSupplierQuote, include_supplier_identity: bool) -> BuyerQuoteOption:
        supplier_label = quote.supplier_label if include_supplier_identity and quote.supplier_label else f"Option {option_number}"
        flags = []
        if quote.price is None:
            flags.append("price_missing")
        if quote.availability == QuoteAvailability.unknown:
            flags.append("stock_unclear")
        if quote.eta_hours is None and quote.eta_text is None:
            flags.append("eta_unclear")

        return BuyerQuoteOption(
            option_number=option_number,
            quote_id=quote.quote_id,
            supplier_label=supplier_label,
            price_text=self._price_text(quote),
            stock_text=self._stock_text(quote),
            eta_text=quote.eta_text or "TBD",
            moq_text=str(quote.minimum_order_qty) if quote.minimum_order_qty is not None else "TBD",
            score=self._option_score(quote),
            flags=flags,
        )

    def _sort_key(self, quote: ParsedSupplierQuote) -> tuple[float, int, float]:
        price = quote.price if quote.price is not None else 10**9
        eta = quote.eta_hours if quote.eta_hours is not None else 10**6
        return (price, eta, -quote.confidence)

    def _non_price_sort_key(self, quote: ParsedSupplierQuote) -> tuple[int, float]:
        eta = quote.eta_hours if quote.eta_hours is not None else 10**6
        return (eta, -quote.confidence)

    def _prices_comparable(self, quotes: list[ParsedSupplierQuote]) -> bool:
        priced = [quote for quote in quotes if quote.price is not None]
        if len(priced) < 2:
            return bool(priced)
        bases = {quote.price_basis or ("unit" if quote.unit else None) for quote in priced}
        units = {(quote.unit or "").lower() for quote in priced}
        return None not in bases and len(bases) == 1 and len(units) == 1

    def _find_cheapest(self, options: list[BuyerQuoteOption], quotes: list[ParsedSupplierQuote]) -> int | None:
        priced = [(option.option_number, quote.price) for option, quote in zip(options, quotes) if quote.price is not None]
        if not priced:
            return None
        return min(priced, key=lambda item: item[1])[0]

    def _find_fastest(self, options: list[BuyerQuoteOption], quotes: list[ParsedSupplierQuote]) -> int | None:
        timed = [(option.option_number, quote.eta_hours) for option, quote in zip(options, quotes) if quote.eta_hours is not None]
        if not timed:
            return None
        return min(timed, key=lambda item: item[1])[0]

    def _price_text(self, quote: ParsedSupplierQuote) -> str:
        if quote.price is None:
            return "TBD"
        effective_basis = quote.price_basis or ("unit" if quote.unit else None)
        if effective_basis == "total":
            return f"{quote.currency} {quote.price:g} total"
        unit = f"/{quote.unit or 'unit'}"
        return f"{quote.currency} {quote.price:g}{unit}"

    def _stock_text(self, quote: ParsedSupplierQuote) -> str:
        if quote.availability == QuoteAvailability.in_stock:
            if quote.available_quantity is not None:
                return f"ready stock, {quote.available_quantity} available"
            return "ready stock"
        if quote.availability == QuoteAvailability.available:
            return "available"
        if quote.availability == QuoteAvailability.made_to_order:
            return "made to order"
        if quote.availability == QuoteAvailability.no_stock:
            return "no stock"
        return "stock unclear"

    def _option_score(self, quote: ParsedSupplierQuote) -> float:
        score = quote.confidence * 0.4
        if quote.price is not None:
            score += 0.25
        if quote.availability in {QuoteAvailability.in_stock, QuoteAvailability.available}:
            score += 0.2
        if quote.eta_hours is not None or quote.eta_text:
            score += 0.1
        if quote.minimum_order_qty is not None:
            score += 0.05
        return round(min(score, 1.0), 3)

    def _build_summary_text(
        self,
        inquiry_id: str,
        product_label: str | None,
        options: list[BuyerQuoteOption],
        cheapest_option_number: int | None,
        fastest_option_number: int | None,
        rejected_count: int,
        no_stock_count: int,
    ) -> str:
        if not options:
            return (
                f"⏳ *Quote update · {product_label or inquiry_id}*\n\n"
                "No usable supplier quote yet. I’ll keep checking."
            )

        lines = [f"🔔 *Quotes ready · {product_label or inquiry_id}*"]
        if cheapest_option_number:
            cheapest = options[cheapest_option_number - 1]
            lines.append(f"*Lowest price:* Quote {cheapest.option_number} at {cheapest.price_text}")
        if fastest_option_number:
            fastest = options[fastest_option_number - 1]
            lines.append(f"*Fastest:* Quote {fastest.option_number}, ETA {fastest.eta_text}")
        if rejected_count or no_stock_count:
            lines.append(f"*Other replies:* {rejected_count} passed, {no_stock_count} no stock")

        lines.append("")
        lines.append("*Available quotes:*")
        for option in options:
            lines.append(
                f"Quote {option.option_number}: {option.price_text} | {option.stock_text} | "
                f"ETA {option.eta_text} | MOQ {option.moq_text}"
            )
        lines.append("")
        lines.append("Review the quote cards below and tap *Accept & Share* on the one you want.")
        return "\n".join(lines)


def parsed_quote_from_dict(data: dict[str, Any], quote_id: str, supplier_id: str, supplier_label: str | None = None) -> ParsedSupplierQuote:
    # Helper for runtime/tests to convert parser output JSON into summary input.
    return ParsedSupplierQuote(
        quote_id=quote_id,
        supplier_id=supplier_id,
        supplier_label=supplier_label,
        response_type=data.get("response_type", QuoteResponseType.unknown),
        price=data.get("price"),
        currency=data.get("currency") or "INR",
        unit=data.get("unit"),
        availability=data.get("availability", QuoteAvailability.unknown),
        available_quantity=data.get("available_quantity"),
        eta_text=data.get("eta_text"),
        eta_hours=data.get("eta_hours"),
        minimum_order_qty=data.get("minimum_order_qty"),
        notes=data.get("notes"),
        price_basis=data.get("price_basis"),
        confidence=data.get("confidence", 0.0),
    )
