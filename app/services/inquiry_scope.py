import re


OUT_OF_SCOPE_GOODS = {
    "bedsheet",
    "bedsheets",
    "clothes",
    "coffee",
    "food",
    "grocery",
    "laptop",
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


def extract_out_of_scope_item(text: str) -> str | None:
    normalized = " ".join(text.lower().split())
    for item in sorted(OUT_OF_SCOPE_GOODS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(item)}\b", normalized):
            return item
    return None


def looks_like_out_of_scope_request(text: str) -> bool:
    normalized = " ".join(text.lower().split())
    item = extract_out_of_scope_item(normalized)
    if not item:
        return False
    has_request = any(word in normalized for word in REQUEST_WORDS)
    return has_request or normalized == item


def out_of_scope_message(text: str) -> str:
    item = extract_out_of_scope_item(text) or "that item"
    return (
        f"Yaar currently accepts only fasteners and industrial hardware requests. "
        f"'{item}' is outside our sourcing scope."
    )
