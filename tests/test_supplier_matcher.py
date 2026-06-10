from app.agentic.supplier_matcher import SupplierCandidate, SupplierMatcher, SupplierMatchInput


def test_matcher_ranks_near_fastener_supplier_for_bolt_inquiry() -> None:
    matcher = SupplierMatcher()
    supplier = SupplierCandidate(
        supplier_id="sup-fasteners",
        shop_name="Verified Fastener Supplier",
        location="Odhav",
        categories=["fasteners"],
        products=["bolts", "screws"],
        materials=["SS304"],
        cities_served=["Ahmedabad"],
        minimum_order_qty=100,
        response_score=0.9,
        quote_quality_score=0.9,
        conversion_score=0.8,
    )

    result = matcher.find_matches(
        SupplierMatchInput(
            product_category="fasteners",
            product_key="bolts",
            structured_json={"material": "SS304", "quantity": 500, "location": "Odhav"},
        ),
        [supplier],
    )

    assert result.matches
    assert result.matches[0].shop_name == "Verified Fastener Supplier"
    assert "product match" in result.matches[0].reasons
    assert "near buyer location" in result.matches[0].reasons


def test_supplier_all_scope_matches_any_product() -> None:
    matcher = SupplierMatcher()
    broad_supplier = SupplierCandidate(
        supplier_id="sup-all",
        shop_name="Universal Industrial Supply",
        location="Odhav",
        categories=["all"],
        products=["all"],
        materials=["all"],
        cities_served=["Ahmedabad"],
        minimum_order_qty=1,
        response_score=0.8,
        quote_quality_score=0.8,
        conversion_score=0.8,
    )

    result = matcher.find_matches(
        SupplierMatchInput(
            product_category="electrical",
            product_key="electrical_items",
            structured_json={"material": "Copper", "quantity": 20, "location": "Odhav"},
        ),
        [broad_supplier],
    )

    assert result.matches[0].supplier_id == "sup-all"
    assert "all-category supplier" in result.matches[0].reasons
    assert "all-product supplier" in result.matches[0].reasons


def test_matcher_filters_inactive_suppliers() -> None:
    matcher = SupplierMatcher()
    inactive = SupplierCandidate(
        supplier_id="inactive",
        shop_name="Closed Shop",
        categories=["fasteners"],
        products=["bolts"],
        materials=["SS304"],
        is_active=False,
    )

    result = matcher.find_matches(
        SupplierMatchInput(product_category="fasteners", product_key="bolts", structured_json={"material": "SS304"}),
        [inactive],
    )

    assert result.matches == []
    assert result.total_candidates == 0


def test_matcher_rejects_wrong_product_even_if_location_matches() -> None:
    matcher = SupplierMatcher()
    bearing_supplier = SupplierCandidate(
        supplier_id="bearing",
        shop_name="Bearing Only",
        location="Odhav",
        categories=["bearings"],
        products=["bearings"],
        cities_served=["Odhav"],
    )

    result = matcher.find_matches(
        SupplierMatchInput(product_category="fasteners", product_key="bolts", structured_json={"location": "Odhav"}),
        [bearing_supplier],
    )

    assert result.matches == []
    assert result.unmatched_reason == "No active supplier matched category/product constraints."
