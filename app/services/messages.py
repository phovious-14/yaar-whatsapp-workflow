from app.models.inquiry import Inquiry
from app.models.quote import Quote


def build_supplier_inquiry_message(inquiry: Inquiry) -> str:
    # Supplier message is structured so replies come back with price/stock/ETA/MOQ.
    short_code = inquiry.short_code or "YQ"
    parts = [
        f"Yaar Request #{short_code}",
        f"Item: {inquiry.product_type or 'Not specified'}",
        f"Spec: {inquiry.specification or 'Not specified'}",
        f"Material: {inquiry.material or 'Not specified'}",
        f"Qty: {inquiry.quantity or 'Not specified'} {inquiry.unit or ''}".strip(),
        f"Location: {inquiry.location or 'Not specified'}",
        f"Urgency: {inquiry.urgency or 'Normal'}",
        "",
        f"Reply with price, stock, ETA, MOQ using #{short_code}.",
    ]
    return "\n".join(parts)


def build_ambiguous_supplier_reply_message(inquiries: list[Inquiry]) -> str:
    # Ask supplier to identify the request when they have multiple open deliveries.
    lines = ["Which Yaar request is this quote for?", ""]
    for inquiry in inquiries:
        lines.append(
            f"#{inquiry.short_code}: {inquiry.product_type or 'item'} "
            f"{inquiry.specification or ''} qty {inquiry.quantity or 'TBD'}".strip()
        )
    lines.extend(["", "Please reply with the request code and quote, e.g. #YQ-AB12CD 5.80/pc ready today."])
    return "\n".join(lines)


def build_buyer_comparison_message(inquiry: Inquiry, quotes: list[Quote]) -> str:
    # Buyer sees masked options from Yaar, not direct supplier contact details.
    received = [quote for quote in quotes if quote.status == "received"]
    if not received:
        return "We have not received supplier quotes yet. Yaar will follow up and update you."

    cheapest = min(received, key=lambda q: q.total_price or q.price_per_unit or 10**12)
    # Fastest quote ignores missing ETA by pushing unknowns to the end.
    fastest = min(received, key=lambda q: q.eta_hours if q.eta_hours is not None else 10**6)

    lines = [
        f"Yaar quote update for {inquiry.product_type or 'your item'}",
        f"Cheapest option: Rs {cheapest.total_price or cheapest.price_per_unit} ({cheapest.notes or 'details available'})",
        f"Fastest: {fastest.eta_hours or 'TBD'} hours",
        "",
        "Available supplier options:",
    ]
    for idx, quote in enumerate(received, start=1):
        stock = "In stock" if quote.stock_available else "Stock unclear"
        lines.append(
            f"Option {idx}: Rs {quote.total_price or quote.price_per_unit or 'TBD'} | {stock} | ETA {quote.eta_hours or 'TBD'}h | MOQ {quote.minimum_order_quantity or 'TBD'}"
        )
    lines.extend(["", "Reply to Yaar with the option number you want to continue with."])
    return "\n".join(lines)
