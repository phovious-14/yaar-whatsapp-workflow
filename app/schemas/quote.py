from pydantic import BaseModel


class ExtractedQuote(BaseModel):
    price_per_unit: float | None = None
    total_price: float | None = None
    currency: str = "INR"
    stock_available: bool | None = None
    available_quantity: int | None = None
    eta_hours: int | None = None
    minimum_order_quantity: int | None = None
    notes: str | None = None
    confidence: float = 0


class QuoteComparison(BaseModel):
    inquiry_id: str
    cheapest_quote_id: str | None
    fastest_quote_id: str | None
    summary: str
    quotes: list[dict]

