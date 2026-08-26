"""Canonical fastener product choices shared by admin onboarding and routing."""

from __future__ import annotations

import re


FASTENER_PRODUCT_GROUPS: tuple[dict, ...] = (
    {
        "id": "bolts",
        "label": "Bolts",
        "specification_key": "bolts",
        "products": (
            {"id": "hex-bolts", "name": "Hex bolts", "aliases": ("hex bolt",)},
            {"id": "carriage-bolts", "name": "Carriage bolts", "aliases": ("coach bolts",)},
            {"id": "flange-bolts", "name": "Flange bolts", "aliases": ()},
            {"id": "anchor-bolts", "name": "Anchor bolts", "aliases": ("foundation anchors",)},
            {"id": "eye-bolts", "name": "Eye bolts", "aliases": ()},
            {"id": "u-bolts", "name": "U-bolts", "aliases": ("u bolts",)},
            {"id": "foundation-bolts", "name": "Foundation bolts", "aliases": ()},
            {"id": "structural-bolts", "name": "Structural bolts", "aliases": ()},
            {"id": "plow-bolts", "name": "Plow bolts", "aliases": ("plough bolts",)},
        ),
    },
    {
        "id": "screws",
        "label": "Screws",
        "specification_key": "screws",
        "products": (
            {"id": "machine-screws", "name": "Machine screws", "aliases": ()},
            {"id": "self-tapping-screws", "name": "Self-tapping screws", "aliases": ("self tapping screw",)},
            {"id": "self-drilling-screws", "name": "Self-drilling screws", "aliases": ("self drilling screw", "tek screws")},
            {"id": "wood-screws", "name": "Wood screws", "aliases": ()},
            {"id": "drywall-screws", "name": "Drywall screws", "aliases": ("gypsum screws",)},
            {
                "id": "socket-head-screws",
                "name": "Socket head screws",
                "aliases": (
                    "allen bolt",
                    "allen bolts",
                    "allen screw",
                    "allen screws",
                    "socket head bolt",
                    "socket head bolts",
                    "socket head cap screw",
                    "socket head cap screws",
                ),
            },
            {"id": "button-head-screws", "name": "Button head screws", "aliases": ()},
            {"id": "countersunk-screws", "name": "Countersunk screws", "aliases": ("cs screws",)},
            {"id": "grub-screws", "name": "Grub screws", "aliases": ("set screws",)},
            {"id": "thumb-screws", "name": "Thumb screws", "aliases": ()},
        ),
    },
    {
        "id": "nuts",
        "label": "Nuts",
        "specification_key": "nuts",
        "products": (
            {"id": "hex-nuts", "name": "Hex nuts", "aliases": ()},
            {"id": "lock-nuts", "name": "Lock nuts", "aliases": ("nyloc nuts", "nylon lock nuts")},
            {"id": "flange-nuts", "name": "Flange nuts", "aliases": ()},
            {"id": "wing-nuts", "name": "Wing nuts", "aliases": ()},
            {"id": "dome-nuts", "name": "Dome nuts", "aliases": ("cap nuts", "acorn nuts")},
            {"id": "coupling-nuts", "name": "Coupling nuts", "aliases": ("extension nuts",)},
            {"id": "castle-nuts", "name": "Castle nuts", "aliases": ("castellated nuts",)},
            {"id": "square-nuts", "name": "Square nuts", "aliases": ()},
            {"id": "t-nuts", "name": "T-nuts", "aliases": ("tee nuts",)},
        ),
    },
    {
        "id": "washers",
        "label": "Washers",
        "specification_key": "washers",
        "products": (
            {"id": "plain-washers", "name": "Plain washers", "aliases": ("flat washers",)},
            {"id": "spring-washers", "name": "Spring washers", "aliases": ()},
            {"id": "lock-washers", "name": "Lock washers", "aliases": ()},
            {"id": "fender-washers", "name": "Fender washers", "aliases": ("penny washers",)},
            {"id": "serrated-washers", "name": "Serrated washers", "aliases": ("toothed washers",)},
            {"id": "wave-washers", "name": "Wave washers", "aliases": ()},
        ),
    },
    {
        "id": "rods-and-studs",
        "label": "Threaded rods and studs",
        "specification_key": "studs",
        "products": (
            {"id": "threaded-rods", "name": "Threaded rods", "aliases": ("threaded bars", "all thread rods"), "specification_key": "threaded_rods"},
            {"id": "stud-bolts", "name": "Stud bolts", "aliases": ("studs",)},
            {"id": "double-end-studs", "name": "Double-end studs", "aliases": ()},
            {"id": "hanger-bolts", "name": "Hanger bolts", "aliases": ()},
        ),
    },
    {
        "id": "rivets",
        "label": "Rivets",
        "specification_key": "rivets",
        "products": (
            {"id": "blind-rivets", "name": "Blind rivets", "aliases": ("pop rivets",)},
            {"id": "solid-rivets", "name": "Solid rivets", "aliases": ()},
            {"id": "semi-tubular-rivets", "name": "Semi-tubular rivets", "aliases": ("tubular rivets",)},
            {"id": "rivet-nuts", "name": "Rivet nuts", "aliases": ("nutserts", "rivnuts")},
        ),
    },
    {
        "id": "anchors",
        "label": "Anchors",
        "specification_key": "anchors",
        "products": (
            {"id": "wall-plugs", "name": "Wall plugs", "aliases": ("rawl plugs",)},
            {"id": "wedge-anchors", "name": "Wedge anchors", "aliases": ()},
            {"id": "sleeve-anchors", "name": "Sleeve anchors", "aliases": ("rawl bolts",)},
            {"id": "drop-in-anchors", "name": "Drop-in anchors", "aliases": ("drop in anchors",)},
            {"id": "chemical-anchors", "name": "Chemical anchors", "aliases": ("chemical fasteners",)},
            {"id": "concrete-screws", "name": "Concrete screws", "aliases": ()},
        ),
    },
    {
        "id": "pins-and-retainers",
        "label": "Pins and retainers",
        "specification_key": "pins",
        "products": (
            {"id": "cotter-pins", "name": "Cotter pins", "aliases": ("split pins",)},
            {"id": "dowel-pins", "name": "Dowel pins", "aliases": ()},
            {"id": "spring-pins", "name": "Spring pins", "aliases": ("roll pins",)},
            {"id": "clevis-pins", "name": "Clevis pins", "aliases": ()},
            {"id": "circlips", "name": "Circlips", "aliases": ("snap rings",), "specification_key": "circlips"},
            {"id": "retaining-rings", "name": "Retaining rings", "aliases": (), "specification_key": "circlips"},
        ),
    },
    {
        "id": "clamps-and-ties",
        "label": "Clamps and ties",
        "specification_key": "clamps",
        "products": (
            {"id": "hose-clamps", "name": "Hose clamps", "aliases": ("jubilee clips",)},
            {"id": "pipe-clamps", "name": "Pipe clamps", "aliases": ()},
            {"id": "p-clips", "name": "P-clips", "aliases": ("p clips",)},
            {"id": "cable-ties", "name": "Cable ties", "aliases": ("zip ties",), "specification_key": "cable_ties"},
        ),
    },
)


FASTENER_PRODUCTS_BY_ID = {
    product["id"]: {**product, "specification_key": product.get("specification_key", group["specification_key"])}
    for group in FASTENER_PRODUCT_GROUPS
    for product in group["products"]
}


BUSINESS_TYPES: tuple[dict[str, str], ...] = (
    {"id": "manufacturer", "label": "Manufacturer"},
    {"id": "distributor", "label": "Distributor"},
    {"id": "dealer", "label": "Dealer"},
    {"id": "wholesaler", "label": "Wholesaler"},
    {"id": "stockist", "label": "Stockist"},
)


def product_names_from_ids(product_ids: list[str]) -> list[str]:
    """Resolve canonical IDs and reject stale or fabricated selections."""
    unknown = [product_id for product_id in product_ids if product_id not in FASTENER_PRODUCTS_BY_ID]
    if unknown:
        raise ValueError(f"Unknown fastener product: {unknown[0]}")
    return list(dict.fromkeys(FASTENER_PRODUCTS_BY_ID[product_id]["name"] for product_id in product_ids))


def product_keys_from_ids(product_ids: list[str]) -> list[str]:
    """Resolve detailed catalog selections to stable specification families."""
    product_names_from_ids(product_ids)
    return list(
        dict.fromkeys(
            FASTENER_PRODUCTS_BY_ID[product_id]["specification_key"]
            for product_id in product_ids
        )
    )


def _normalize_catalog_value(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


FASTENER_PRODUCT_ID_BY_VALUE = {
    _normalize_catalog_value(value): product_id
    for product_id, product in FASTENER_PRODUCTS_BY_ID.items()
    for value in (product_id, product["name"], *product["aliases"])
}


def identify_catalog_product_id(*values: str | None) -> str | None:
    """Identify the most specific catalog product explicitly named in text."""
    normalized = _normalize_catalog_value(" ".join(str(value or "") for value in values))
    if not normalized:
        return None
    padded = f" {normalized} "
    candidates = sorted(
        FASTENER_PRODUCT_ID_BY_VALUE.items(),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    for phrase, product_id in candidates:
        if f" {phrase} " in padded:
            return product_id
    return None


def catalog_selection_from_values(values: list[str]) -> dict[str, list[str]]:
    """Split legacy display values into canonical catalog capabilities and custom entries."""
    product_ids: list[str] = []
    custom_products: list[str] = []
    for value in values:
        cleaned = str(value).strip()
        if not cleaned:
            continue
        product_id = FASTENER_PRODUCT_ID_BY_VALUE.get(_normalize_catalog_value(cleaned))
        if product_id:
            product_ids.append(product_id)
        else:
            custom_products.append(cleaned)
    product_ids = list(dict.fromkeys(product_ids))
    return {
        "product_ids": product_ids,
        "product_names": product_names_from_ids(product_ids),
        "product_keys": product_keys_from_ids(product_ids),
        "custom_products": list(dict.fromkeys(custom_products)),
    }


def public_onboarding_options(
    specifications_by_key: dict[str, dict] | None = None,
) -> dict:
    specifications_by_key = specifications_by_key or {}
    return {
        "business_types": list(BUSINESS_TYPES),
        "product_groups": [
            {
                "id": group["id"],
                "label": group["label"],
                "products": [
                    {
                        "id": product["id"],
                        "name": product["name"],
                        "aliases": list(product["aliases"]),
                        "product_key": product.get("specification_key", group["specification_key"]),
                        "product_specification_id": specifications_by_key.get(
                            product.get("specification_key", group["specification_key"]), {}
                        ).get("id"),
                        "schema_status": specifications_by_key.get(
                            product.get("specification_key", group["specification_key"]), {}
                        ).get("status", "missing"),
                        "schema_ready": specifications_by_key.get(
                            product.get("specification_key", group["specification_key"]), {}
                        ).get("status") == "published",
                        "supplier_fields": specifications_by_key.get(
                            product.get("specification_key", group["specification_key"]), {}
                        ).get("supplier_fields", []),
                    }
                    for product in group["products"]
                ],
            }
            for group in FASTENER_PRODUCT_GROUPS
        ],
    }
