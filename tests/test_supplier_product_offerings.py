import pytest
from unittest.mock import AsyncMock, MagicMock

from app.models.product_spec import SupplierProductOffering
from app.models.user import Supplier
from app.services.supplier_product_offerings import (
    matching_offerings_for_suppliers,
    normalize_capabilities,
    normalize_capabilities_for_update,
    replace_supplier_offerings,
)


def test_supplier_capabilities_keep_only_schema_fields_and_ignore_quantity() -> None:
    result = normalize_capabilities(
        {
            "diameter": ["M6-M20", "M6-M20", " M24 "],
            "material": "SS304",
            "quantity": ["1000"],
        },
        {"diameter", "material", "quantity"},
    )

    assert result == {
        "diameter": ["M6-M20", "M24"],
        "material": ["SS304"],
    }


def test_supplier_capabilities_reject_fields_outside_master_schema() -> None:
    with pytest.raises(ValueError, match="Unknown supplier capability field"):
        normalize_capabilities({"invented_field": ["value"]}, {"diameter"})


def test_schema_evolution_preserves_existing_retired_capabilities() -> None:
    result = normalize_capabilities_for_update(
        {"material": ["SS 304"], "retired_finish": ["zinc"]},
        {"material"},
        {"material": ["MS"], "retired_finish": ["zinc"]},
    )

    assert result == {"material": ["SS 304"], "retired_finish": ["zinc"]}


def test_schema_evolution_rejects_new_unknown_capabilities() -> None:
    with pytest.raises(ValueError, match="made_up"):
        normalize_capabilities_for_update(
            {"material": ["SS 304"], "made_up": ["x"]},
            {"material"},
            {"material": ["MS"]},
        )


@pytest.mark.asyncio
async def test_matching_offerings_keep_catalog_products_separate() -> None:
    rows = [
        SupplierProductOffering(
            supplier_id="supplier-1",
            catalog_product_id="hex-bolts",
            product_key="bolts",
            product_name="Hex bolts",
            capabilities_json={"diameter": ["M6"]},
            schema_version=2,
            is_active=True,
        ),
        SupplierProductOffering(
            supplier_id="supplier-1",
            catalog_product_id="carriage-bolts",
            product_key="bolts",
            product_name="Carriage bolts",
            capabilities_json={"diameter": ["M8"]},
            schema_version=2,
            is_active=True,
        ),
    ]
    offering_result = MagicMock()
    offering_result.scalars.return_value = rows
    variant_result = MagicMock()
    variant_result.scalars.return_value = []
    session = AsyncMock()
    session.execute.side_effect = [offering_result, variant_result]

    offerings = await matching_offerings_for_suppliers(session, ["supplier-1"])

    assert offerings["supplier-1"] == [
        {
            "catalog_product_id": "hex-bolts",
            "product_key": "bolts",
            "product_name": "Hex bolts",
            "capabilities": {"diameter": ["M6"]},
            "schema_version": 2,
            "schema_release_sha256": None,
            "variants": [],
        },
        {
            "catalog_product_id": "carriage-bolts",
            "product_key": "bolts",
            "product_name": "Carriage bolts",
            "capabilities": {"diameter": ["M8"]},
            "schema_version": 2,
            "schema_release_sha256": None,
            "variants": [],
        },
    ]


@pytest.mark.asyncio
async def test_inactive_offerings_are_removed_from_supplier_matching_metadata(monkeypatch) -> None:
    supplier = Supplier(
        id="11111111-1111-4111-8111-111111111111",
        user_id="22222222-2222-4222-8222-222222222222",
        shop_name="Schema Safe Fasteners",
        products=[],
        metadata_json={},
    )
    rows = [
        SupplierProductOffering(
            supplier_id=supplier.id,
            catalog_product_id="hex-bolts",
            product_key="bolts",
            product_name="Hex bolts",
            capabilities_json={},
            is_active=True,
        ),
        SupplierProductOffering(
            supplier_id=supplier.id,
            catalog_product_id="hex-nuts",
            product_key="nuts",
            product_name="Hex nuts",
            capabilities_json={},
            is_active=True,
        ),
    ]
    monkeypatch.setattr(
        "app.services.supplier_product_offerings.sync_supplier_offerings",
        AsyncMock(return_value=rows),
    )
    monkeypatch.setattr(
        "app.services.supplier_product_offerings.get_template",
        AsyncMock(return_value=None),
    )
    session = AsyncMock()

    await replace_supplier_offerings(
        session,
        supplier,
        [
            {"catalog_product_id": "hex-bolts", "is_active": True},
            {"catalog_product_id": "hex-nuts", "is_active": False},
        ],
    )

    assert supplier.products == ["Hex bolts"]
    assert supplier.metadata_json["product_ids"] == ["hex-bolts"]
    assert supplier.metadata_json["product_keys"] == ["bolts"]
