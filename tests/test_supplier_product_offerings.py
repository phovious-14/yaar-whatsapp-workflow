import pytest

from app.services.supplier_product_offerings import normalize_capabilities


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
