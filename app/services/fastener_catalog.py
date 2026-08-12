"""Canonical fastener product choices shared by admin onboarding and routing."""

from __future__ import annotations


FASTENER_PRODUCT_GROUPS: tuple[dict, ...] = (
    {
        "id": "bolts",
        "label": "Bolts",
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
        "products": (
            {"id": "machine-screws", "name": "Machine screws", "aliases": ()},
            {"id": "self-tapping-screws", "name": "Self-tapping screws", "aliases": ("self tapping screw",)},
            {"id": "self-drilling-screws", "name": "Self-drilling screws", "aliases": ("self drilling screw", "tek screws")},
            {"id": "wood-screws", "name": "Wood screws", "aliases": ()},
            {"id": "drywall-screws", "name": "Drywall screws", "aliases": ("gypsum screws",)},
            {"id": "socket-head-screws", "name": "Socket head screws", "aliases": ("allen bolts", "allen screws", "socket head cap screws")},
            {"id": "button-head-screws", "name": "Button head screws", "aliases": ()},
            {"id": "countersunk-screws", "name": "Countersunk screws", "aliases": ("cs screws",)},
            {"id": "grub-screws", "name": "Grub screws", "aliases": ("set screws",)},
            {"id": "thumb-screws", "name": "Thumb screws", "aliases": ()},
        ),
    },
    {
        "id": "nuts",
        "label": "Nuts",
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
        "products": (
            {"id": "threaded-rods", "name": "Threaded rods", "aliases": ("threaded bars", "all thread rods")},
            {"id": "stud-bolts", "name": "Stud bolts", "aliases": ("studs",)},
            {"id": "double-end-studs", "name": "Double-end studs", "aliases": ()},
            {"id": "hanger-bolts", "name": "Hanger bolts", "aliases": ()},
        ),
    },
    {
        "id": "rivets",
        "label": "Rivets",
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
        "products": (
            {"id": "cotter-pins", "name": "Cotter pins", "aliases": ("split pins",)},
            {"id": "dowel-pins", "name": "Dowel pins", "aliases": ()},
            {"id": "spring-pins", "name": "Spring pins", "aliases": ("roll pins",)},
            {"id": "clevis-pins", "name": "Clevis pins", "aliases": ()},
            {"id": "circlips", "name": "Circlips", "aliases": ("snap rings",)},
            {"id": "retaining-rings", "name": "Retaining rings", "aliases": ()},
        ),
    },
    {
        "id": "clamps-and-ties",
        "label": "Clamps and ties",
        "products": (
            {"id": "hose-clamps", "name": "Hose clamps", "aliases": ("jubilee clips",)},
            {"id": "pipe-clamps", "name": "Pipe clamps", "aliases": ()},
            {"id": "p-clips", "name": "P-clips", "aliases": ("p clips",)},
            {"id": "cable-ties", "name": "Cable ties", "aliases": ("zip ties",)},
        ),
    },
)


FASTENER_PRODUCTS_BY_ID = {
    product["id"]: product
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


def public_onboarding_options() -> dict:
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
                    }
                    for product in group["products"]
                ],
            }
            for group in FASTENER_PRODUCT_GROUPS
        ],
    }
