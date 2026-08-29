from app.services.fastener_catalog import public_onboarding_options


def test_selectable_onboarding_options_hide_archived_product_families() -> None:
    options = public_onboarding_options(
        {
            "bolts": {"id": "spec-bolts", "status": "published", "supplier_fields": []},
            "washers": {"id": "spec-washers", "status": "archived", "supplier_fields": []},
        },
        selectable_only=True,
    )

    group_ids = {group["id"] for group in options["product_groups"]}
    assert "bolts" in group_ids
    assert "washers" not in group_ids
    assert all(product["schema_ready"] for group in options["product_groups"] for product in group["products"])


def test_diagnostic_onboarding_options_can_still_report_archived_schemas() -> None:
    options = public_onboarding_options(
        {"washers": {"id": "spec-washers", "status": "archived", "supplier_fields": []}},
    )

    washer_products = next(group for group in options["product_groups"] if group["id"] == "washers")["products"]
    assert washer_products
    assert {product["schema_status"] for product in washer_products} == {"archived"}
