import asyncio
from app.agentic.quote_parser import (
    QuoteAvailability,
    QuoteResponseType,
    SupplierQuoteParseInput,
    SupplierQuoteParserAgent,
)


def test_quote_parser_extracts_complete_supplier_quote() -> None:
    parser = SupplierQuoteParserAgent()

    output = asyncio.run(parser.parse(
        SupplierQuoteParseInput(
            inquiry_id="inq-1",
            supplier_id="sup-1",
            raw_reply="Rs 10 per pc, ready stock 500 pcs, ETA today, MOQ 100",
        )
    ))

    assert output.response_type == QuoteResponseType.quote
    assert output.price == 10
    assert output.currency == "INR"
    assert output.unit == "piece"
    assert output.availability == QuoteAvailability.in_stock
    assert output.available_quantity == 500
    assert output.eta_text == "today"
    assert output.eta_hours == 0
    assert output.minimum_order_qty == 100
    assert output.missing_fields == []
    assert output.needs_clarification is False


def test_quote_parser_marks_short_quote_as_incomplete() -> None:
    parser = SupplierQuoteParserAgent()

    output = asyncio.run(parser.parse(
        SupplierQuoteParseInput(
            inquiry_id="inq-1",
            supplier_id="sup-1",
            raw_reply="10 rs per pcs today",
        )
    ))

    assert output.response_type == QuoteResponseType.quote
    assert output.price == 10
    assert output.unit == "piece"
    assert output.eta_text == "today"
    assert output.missing_fields == ["stock", "moq"]
    assert output.needs_clarification is True


def test_quote_parser_handles_no_stock_without_clarification() -> None:
    parser = SupplierQuoteParserAgent()

    output = asyncio.run(parser.parse(
        SupplierQuoteParseInput(
            inquiry_id="inq-1",
            supplier_id="sup-1",
            raw_reply="No stock right now",
        )
    ))

    assert output.response_type == QuoteResponseType.no_stock
    assert output.availability == QuoteAvailability.no_stock
    assert output.missing_fields == []
    assert output.needs_clarification is False


def test_quote_parser_handles_rejection() -> None:
    parser = SupplierQuoteParserAgent()

    output = asyncio.run(parser.parse(
        SupplierQuoteParseInput(
            inquiry_id="inq-1",
            supplier_id="sup-1",
            raw_reply="Cannot quote this item",
        )
    ))

    assert output.response_type == QuoteResponseType.reject
    assert output.price is None
    assert output.missing_fields == []


def test_quote_parser_handles_gujarati_no_stock_hint() -> None:
    parser = SupplierQuoteParserAgent()

    output = asyncio.run(parser.parse(
        SupplierQuoteParseInput(
            inquiry_id="inq-1",
            supplier_id="sup-1",
            raw_reply="stock nathi",
        )
    ))

    assert output.response_type == QuoteResponseType.no_stock
    assert output.availability == QuoteAvailability.no_stock
