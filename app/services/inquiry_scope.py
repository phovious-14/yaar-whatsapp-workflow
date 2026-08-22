import re
from dataclasses import dataclass
from typing import Any, Literal


OUT_OF_SCOPE_GOODS = {
    "bedsheet",
    "bedsheets",
    "clothes",
    "coffee",
    "food",
    "grocery",
    "laptop",
    "lunch box",
    "lunch boxes",
    "medicine",
    "milk",
    "mobile phone",
    "pizza",
    "shampoo",
    "shoes",
    "soap",
    "tea",
    "towel",
    "towels",
    "towl",
}

INDUSTRIAL_TERMS = {
    "anchor",
    "bearing",
    "bolt",
    "bush",
    "carbide",
    "chain",
    "clamp",
    "connector",
    "coupling",
    "drill",
    "electrode",
    "fastener",
    "fitting",
    "flange",
    "gasket",
    "gear",
    "hardware",
    "hose",
    "hydraulic",
    "insert",
    "keyway",
    "lubricant",
    "nut",
    "o-ring",
    "pneumatic",
    "pulley",
    "reamer",
    "rivet",
    "seal",
    "section",
    "shim",
    "socket",
    "spacer",
    "spring",
    "sprocket",
    "screw",
    "tap",
    "tool",
    "valve",
    "washer",
    "welding",
}

REQUEST_WORDS = {
    "buy",
    "chahiye",
    "joiye",
    "looking for",
    "need",
    "require",
    "source",
    "want",
}

GENERIC_PRODUCT_KEYS = {"", "unknown", "other", "generic", "custom", "dynamic"}
INDUSTRIAL_CATEGORIES = {
    "bearings",
    "fasteners",
    "industrial_hardware",
    "pipes_and_fittings",
    "raw_materials",
    "tools",
}
QUANTITY_FIELDS = {"quantity", "qty", "minimum_order_qty", "moq"}
LOCATION_FIELDS = {"location", "delivery_area", "address", "city"}
PRODUCT_FIELDS = {"product", "product_name", "item"}


@dataclass(frozen=True, slots=True)
class InquiryScopeDecision:
    status: Literal["in_scope", "out_of_scope", "needs_review"]
    reason: str
    item: str | None = None


def _normalized(text: str) -> str:
    return " ".join(str(text or "").lower().split())


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:[-./][a-z0-9]+)*", _normalized(text))


def _looks_like_gibberish_token(token: str) -> bool:
    letters = re.sub(r"[^a-z]", "", token.lower())
    if len(letters) < 5:
        return False
    if not re.search(r"[aeiou]", letters):
        return True
    if re.search(r"(.)\1{3,}", letters):
        return True
    consonant_runs = re.findall(r"[^aeiou\W]+", letters)
    return any(len(run) >= 5 for run in consonant_runs)


def extract_out_of_scope_item(text: str) -> str | None:
    normalized = _normalized(text)
    for item in sorted(OUT_OF_SCOPE_GOODS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(item)}\b", normalized):
            return item
    return None


def looks_like_out_of_scope_request(text: str) -> bool:
    normalized = _normalized(text)
    item = extract_out_of_scope_item(normalized)
    if not item:
        return False
    has_request = any(word in normalized for word in REQUEST_WORDS)
    return has_request or normalized == item


def classify_inquiry_scope(
    text: str,
    *,
    product_key: str | None = None,
    product_category: str | None = None,
    product_name: str | None = None,
) -> InquiryScopeDecision:
    normalized = _normalized(text)
    explicit_item = extract_out_of_scope_item(normalized)
    if explicit_item:
        return InquiryScopeDecision("out_of_scope", "known_non_industrial_item", explicit_item)

    combined = _normalized(" ".join(filter(None, [normalized, product_key, product_category, product_name])))
    if any(re.search(rf"\b{re.escape(term)}s?\b", combined) for term in INDUSTRIAL_TERMS):
        return InquiryScopeDecision("in_scope", "recognized_industrial_term", product_name)

    normalized_category = _normalized(product_category or "").replace(" ", "_")
    if normalized_category in INDUSTRIAL_CATEGORIES:
        return InquiryScopeDecision("in_scope", "recognized_industrial_category", product_name or product_key)

    content_tokens = [
        token
        for token in _tokens(normalized)
        if token not in REQUEST_WORDS and token not in {"i", "a", "an", "the", "for", "some", "please"}
    ]
    if content_tokens and any(_looks_like_gibberish_token(token) for token in content_tokens):
        return InquiryScopeDecision("out_of_scope", "unrecognizable_product_text", content_tokens[0])
    return InquiryScopeDecision("needs_review", "product_not_recognized", product_name)


def validate_spec_value(field: str, value: Any) -> str | int | float | bool | list[str]:
    key = _normalized(field).replace(" ", "_")
    if value is None:
        raise ValueError("Specification value is required")
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if key in QUANTITY_FIELDS and value <= 0:
            raise ValueError("Quantity must be greater than zero")
        return value
    if isinstance(value, (list, tuple, set)):
        if not value or len(value) > 20:
            raise ValueError("Choose between 1 and 20 specification values")
        cleaned_values = [" ".join(str(item).split()) for item in value]
        if any(not item or len(item) > 120 or not re.search(r"[a-zA-Z0-9]", item) for item in cleaned_values):
            raise ValueError("Enter recognizable specification values")
        return list(dict.fromkeys(cleaned_values))

    cleaned = " ".join(str(value).split())
    if not cleaned:
        raise ValueError("Specification value is required")
    if len(cleaned) > 240:
        raise ValueError("Specification value is too long")
    if key in QUANTITY_FIELDS:
        match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z][a-zA-Z0-9 /.-]{0,20})?", cleaned)
        if not match or float(match.group(1)) <= 0:
            raise ValueError("Enter a valid quantity, such as 500 pcs")
    elif key in PRODUCT_FIELDS:
        decision = classify_inquiry_scope(cleaned, product_name=cleaned)
        if decision.status != "in_scope":
            raise ValueError("Enter a recognized fastener or industrial hardware item")
    elif key not in LOCATION_FIELDS:
        words = _tokens(cleaned)
        if words and any(_looks_like_gibberish_token(word) for word in words):
            raise ValueError("Enter a recognizable technical specification")
        if not re.search(r"[a-zA-Z0-9]", cleaned):
            raise ValueError("Enter a recognizable technical specification")
    return cleaned


def out_of_scope_message(text: str) -> str:
    item = extract_out_of_scope_item(text)
    if item:
        return (
            "Yaar currently accepts only fasteners and industrial hardware requests. "
            f"'{item}' is outside our sourcing scope."
        )
    return (
        "I could not recognize this as a fastener or industrial hardware request. "
        "Please send the item name, such as M8 bolt, bearing, rivet, valve, or tool insert."
    )
