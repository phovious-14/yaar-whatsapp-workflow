import asyncio
from unittest.mock import AsyncMock

from app.agentic.supplier_matcher import (
    SupplierCandidate,
    SupplierCapabilityVariantCandidate,
    SupplierMatcher,
    SupplierMatchInput,
    SupplierOfferingCandidate,
)
from app.models.inquiry import Inquiry
from app.models.user import Supplier
from app.services.workflow_orchestrator import WorkflowOrchestrator


def test_matcher_singularizes_nut_product_family() -> None:
    matcher = SupplierMatcher()
    assert matcher._match_list("nuts", ["Hex nuts", "Wing nuts"]) > 0


def test_radius_filter_requires_coordinates_on_both_sides() -> None:
    orchestrator = WorkflowOrchestrator()
    inquiry = Inquiry(id="inquiry-1", buyer_id="buyer-1", metadata_json={})
    supplier = Supplier(
        id="supplier-1",
        user_id="user-1",
        metadata_json={"gps": {"latitude": 23.02, "longitude": 72.57}},
    )

    eligible = asyncio.run(orchestrator._supplier_within_radius(AsyncMock(), inquiry, supplier))

    assert eligible is False


def test_radius_filter_uses_database_supplier_place(monkeypatch) -> None:
    orchestrator = WorkflowOrchestrator()
    inquiry = Inquiry(
        id="inquiry-1",
        buyer_id="buyer-1",
        metadata_json={"gps": {"latitude": 23.0225, "longitude": 72.5714}},
    )
    supplier = Supplier(
        id="supplier-1",
        user_id="user-1",
        metadata_json={
            "gps": {"latitude": 23.0325, "longitude": 72.5714},
            "service_radius_km": 2,
        },
    )

    session = AsyncMock()
    radius_check = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "app.services.workflow_orchestrator.supplier_within_delivery_radius",
        radius_check,
    )

    eligible = asyncio.run(orchestrator._supplier_within_radius(session, inquiry, supplier))

    assert eligible is True
    radius_check.assert_awaited_once_with(
        session,
        supplier_id="supplier-1",
        buyer_latitude=23.0225,
        buyer_longitude=72.5714,
    )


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
        distance_km=2.5,
        service_radius_km=25,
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
    assert "2.5 km from delivery point" in result.matches[0].reasons


def test_matcher_matches_product_family_to_specific_supplier_products() -> None:
    matcher = SupplierMatcher()
    supplier = SupplierCandidate(
        supplier_id="nut-supplier",
        shop_name="Nut Stockist",
        categories=["fasteners"],
        products=["Hex nuts", "Wing nuts", "Lock nuts"],
        distance_km=4.0,
        service_radius_km=30,
    )

    result = matcher.find_matches(
        SupplierMatchInput(product_category="fasteners", product_key="nuts"),
        [supplier],
    )

    assert result.matches
    assert result.matches[0].supplier_id == "nut-supplier"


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


def test_matcher_rejects_known_supplier_capability_mismatch() -> None:
    matcher = SupplierMatcher()
    supplier = SupplierCandidate(
        supplier_id="m8-only",
        shop_name="M8 Bolt Stockist",
        categories=["fasteners"],
        product_keys=["bolts"],
        capabilities_by_product={
            "bolts": {"diameter": ["M8"], "material": ["SS304"]},
        },
    )

    result = matcher.find_matches(
        SupplierMatchInput(
            product_category="fasteners",
            product_key="bolts",
            structured_json={"diameter": "M10", "material": "SS304", "quantity": 100},
        ),
        [supplier],
    )

    assert result.matches == []


def test_matcher_accepts_supplier_numeric_capability_range() -> None:
    matcher = SupplierMatcher()
    supplier = SupplierCandidate(
        supplier_id="range-stockist",
        shop_name="Metric Bolt Stockist",
        categories=["fasteners"],
        product_keys=["bolts"],
        capabilities_by_product={"bolts": {"diameter": ["M6-M20"]}},
    )

    result = matcher.find_matches(
        SupplierMatchInput(
            product_category="fasteners",
            product_key="bolts",
            structured_json={"diameter": "M12", "quantity": 100},
        ),
        [supplier],
    )

    assert result.matches
    assert "requested specifications supported" in result.matches[0].reasons


def test_exact_hex_bolt_does_not_borrow_m8_from_other_bolt_offerings() -> None:
    matcher = SupplierMatcher()
    supplier = SupplierCandidate(
        supplier_id="abc-fasteners",
        shop_name="ABC Fasteners",
        categories=["fasteners"],
        product_keys=["bolts"],
        offerings=[
            SupplierOfferingCandidate(
                catalog_product_id="hex-bolts",
                product_key="bolts",
                product_name="Hex bolts",
                capabilities={"diameter": ["M6"], "material": ["MS"]},
            ),
            SupplierOfferingCandidate(
                catalog_product_id="carriage-bolts",
                product_key="bolts",
                product_name="Carriage bolts",
                capabilities={"diameter": ["M8"], "material": ["GI"]},
            ),
        ],
        requires_verified_offering=True,
    )

    result = matcher.find_matches(
        SupplierMatchInput(
            product_category="fasteners",
            product_key="bolts",
            catalog_product_id="hex-bolts",
            structured_json={"diameter": "M8", "material": "GI", "quantity": 54},
        ),
        [supplier],
    )

    assert result.matches == []


def test_generic_bolt_request_matches_one_complete_offering() -> None:
    matcher = SupplierMatcher()
    supplier = SupplierCandidate(
        supplier_id="abc-fasteners",
        shop_name="ABC Fasteners",
        categories=["fasteners"],
        product_keys=["bolts"],
        offerings=[
            SupplierOfferingCandidate(
                catalog_product_id="hex-bolts",
                product_key="bolts",
                product_name="Hex bolts",
                capabilities={"diameter": ["M6"], "material": ["MS"]},
            ),
            SupplierOfferingCandidate(
                catalog_product_id="carriage-bolts",
                product_key="bolts",
                product_name="Carriage bolts",
                capabilities={"diameter": ["M8"], "material": ["GI"]},
            ),
        ],
        requires_verified_offering=True,
    )

    result = matcher.find_matches(
        SupplierMatchInput(
            product_category="fasteners",
            product_key="bolts",
            structured_json={"diameter": "M8", "material": "GI", "quantity": 54},
        ),
        [supplier],
    )

    assert result.matches[0].catalog_product_id == "carriage-bolts"


def test_exact_supplier_variants_do_not_create_cross_combination() -> None:
    matcher = SupplierMatcher()
    supplier = SupplierCandidate(
        supplier_id="variant-stockist",
        shop_name="Variant Stockist",
        categories=["fasteners"],
        product_keys=["bolts"],
        offerings=[
            SupplierOfferingCandidate(
                catalog_product_id="hex-bolts",
                product_key="bolts",
                product_name="Hex bolts",
                variants=[
                    SupplierCapabilityVariantCandidate(
                        id="hex-m3",
                        attributes={"head_type": ["Hex"], "diameter": ["M3"]},
                    ),
                    SupplierCapabilityVariantCandidate(
                        id="round-m8",
                        attributes={"head_type": ["Round"], "diameter": ["M8"]},
                    ),
                ],
            )
        ],
        requires_verified_offering=True,
    )

    result = matcher.find_matches(
        SupplierMatchInput(
            product_category="fasteners",
            product_key="bolts",
            catalog_product_id="hex-bolts",
            structured_json={"head_type": "Hex", "diameter": "M8"},
        ),
        [supplier],
    )

    assert result.matches == []


def test_exact_supplier_variant_reports_the_atomic_match() -> None:
    matcher = SupplierMatcher()
    supplier = SupplierCandidate(
        supplier_id="variant-stockist",
        shop_name="Variant Stockist",
        categories=["fasteners"],
        product_keys=["bolts"],
        offerings=[
            SupplierOfferingCandidate(
                catalog_product_id="hex-bolts",
                product_key="bolts",
                product_name="Hex bolts",
                variants=[
                    SupplierCapabilityVariantCandidate(
                        id="hex-m3",
                        attributes={"head_type": ["Hex"], "diameter": ["M3"]},
                    ),
                    SupplierCapabilityVariantCandidate(
                        id="round-m8",
                        attributes={"head_type": ["Round"], "diameter": ["M8"]},
                    ),
                ],
            )
        ],
        requires_verified_offering=True,
    )

    result = matcher.find_matches(
        SupplierMatchInput(
            product_category="fasteners",
            product_key="bolts",
            catalog_product_id="hex-bolts",
            structured_json={"head_type": "Round", "diameter": "M8"},
        ),
        [supplier],
    )

    assert result.matches[0].matched_variant_id == "round-m8"
    assert result.matches[0].matched_attributes == {"head_type": ["Round"], "diameter": ["M8"]}


def test_matcher_never_builds_capability_from_multiple_offerings() -> None:
    matcher = SupplierMatcher()
    supplier = SupplierCandidate(
        supplier_id="split-capabilities",
        shop_name="Split Capabilities",
        categories=["fasteners"],
        product_keys=["bolts"],
        offerings=[
            SupplierOfferingCandidate(
                catalog_product_id="hex-bolts",
                product_key="bolts",
                product_name="Hex bolts",
                capabilities={"diameter": ["M8"], "material": ["MS"]},
            ),
            SupplierOfferingCandidate(
                catalog_product_id="carriage-bolts",
                product_key="bolts",
                product_name="Carriage bolts",
                capabilities={"diameter": ["M6"], "material": ["SS304"]},
            ),
        ],
        requires_verified_offering=True,
    )

    result = matcher.find_matches(
        SupplierMatchInput(
            product_category="fasteners",
            product_key="bolts",
            structured_json={"diameter": "M8", "material": "SS304"},
        ),
        [supplier],
    )

    assert result.matches == []


def test_verified_offering_must_cover_every_requested_technical_field() -> None:
    matcher = SupplierMatcher()
    supplier = SupplierCandidate(
        supplier_id="missing-finish",
        shop_name="Missing Finish",
        categories=["fasteners"],
        product_keys=["bolts"],
        offerings=[
            SupplierOfferingCandidate(
                catalog_product_id="hex-bolts",
                product_key="bolts",
                product_name="Hex bolts",
                capabilities={"diameter": ["M8"]},
            )
        ],
        requires_verified_offering=True,
    )

    result = matcher.find_matches(
        SupplierMatchInput(
            product_category="fasteners",
            product_key="bolts",
            catalog_product_id="hex-bolts",
            structured_json={"diameter": "M8", "finish": "Copper"},
        ),
        [supplier],
    )

    assert result.matches == []
