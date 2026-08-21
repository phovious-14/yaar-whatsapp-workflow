import asyncio
from app.agentic.quote_parser import QuoteAvailability, QuoteResponseType
from app.agentic.quote_summarizer import BuyerQuoteSummaryInput, BuyerQuoteSummarizerAgent, ParsedSupplierQuote


def test_quote_summarizer_picks_cheapest_and_fastest_separately() -> None:
    summarizer = BuyerQuoteSummarizerAgent()

    summary = asyncio.run(summarizer.summarize(
        BuyerQuoteSummaryInput(
            inquiry_id="YQ-1",
            product_label="bolts",
            quotes=[
                ParsedSupplierQuote(
                    quote_id="q1",
                    supplier_id="s1",
                    price=10,
                    unit="piece",
                    availability=QuoteAvailability.in_stock,
                    available_quantity=500,
                    eta_text="today",
                    eta_hours=8,
                    minimum_order_qty=100,
                    confidence=0.9,
                ),
                ParsedSupplierQuote(
                    quote_id="q2",
                    supplier_id="s2",
                    price=9.5,
                    unit="piece",
                    availability=QuoteAvailability.available,
                    eta_text="tomorrow",
                    eta_hours=24,
                    minimum_order_qty=500,
                    confidence=0.88,
                ),
                ParsedSupplierQuote(
                    quote_id="q3",
                    supplier_id="s3",
                    price=11,
                    unit="piece",
                    availability=QuoteAvailability.in_stock,
                    eta_text="2 hours",
                    eta_hours=2,
                    minimum_order_qty=50,
                    confidence=0.86,
                ),
            ],
        )
    ))

    assert summary.cheapest_option_number == 1
    assert summary.fastest_option_number == 3
    assert summary.available_options_count == 3
    assert summary.options[0].price_text == "INR 9.5/piece"
    assert "*Lowest price:* Quote 1 at INR 9.5/piece" in summary.summary_text
    assert "*Fastest:* Quote 3, ETA 2 hours" in summary.summary_text
    assert "tap *Accept & Share*" in summary.summary_text
    assert "Reply with the option number" not in summary.summary_text


def test_quote_summarizer_masks_supplier_identity_by_default() -> None:
    summarizer = BuyerQuoteSummarizerAgent()

    summary = asyncio.run(summarizer.summarize(
        BuyerQuoteSummaryInput(
            inquiry_id="YQ-1",
            product_label="bolts",
            quotes=[
                ParsedSupplierQuote(
                    quote_id="q1",
                    supplier_id="s1",
                    supplier_label="Jay Ambe Fasteners",
                    price=10,
                    availability=QuoteAvailability.in_stock,
                    eta_text="today",
                    eta_hours=8,
                    confidence=0.9,
                )
            ],
        )
    ))

    assert summary.options[0].supplier_label == "Option 1"
    assert "Jay Ambe" not in summary.summary_text


def test_quote_summarizer_can_include_supplier_identity_when_allowed() -> None:
    summarizer = BuyerQuoteSummarizerAgent()

    summary = asyncio.run(summarizer.summarize(
        BuyerQuoteSummaryInput(
            inquiry_id="YQ-1",
            include_supplier_identity=True,
            quotes=[
                ParsedSupplierQuote(
                    quote_id="q1",
                    supplier_id="s1",
                    supplier_label="Jay Ambe Fasteners",
                    price=10,
                    availability=QuoteAvailability.in_stock,
                    eta_text="today",
                    eta_hours=8,
                    confidence=0.9,
                )
            ],
        )
    ))

    assert summary.options[0].supplier_label == "Jay Ambe Fasteners"


def test_quote_summarizer_counts_rejections_and_no_stock() -> None:
    summarizer = BuyerQuoteSummarizerAgent()

    summary = asyncio.run(summarizer.summarize(
        BuyerQuoteSummaryInput(
            inquiry_id="YQ-1",
            product_label="bolts",
            quotes=[
                ParsedSupplierQuote(quote_id="q1", supplier_id="s1", response_type=QuoteResponseType.reject),
                ParsedSupplierQuote(
                    quote_id="q2",
                    supplier_id="s2",
                    response_type=QuoteResponseType.no_stock,
                    availability=QuoteAvailability.no_stock,
                ),
            ],
        )
    ))

    assert summary.options == []
    assert summary.rejected_count == 1
    assert summary.no_stock_count == 1
    assert summary.needs_more_quotes is True
