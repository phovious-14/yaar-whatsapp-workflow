import pytest

from app.agentic.spec_templates import ProductTemplate, SpecField
from app.services.supplier_capability_variants import (
    normalize_variant_attributes,
    validate_variant_attributes,
    variant_canonical_key,
)


def _template() -> ProductTemplate:
    return ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        fields=[
            SpecField(
                key="head_type",
                label="Head type",
                question="Which head type?",
                options=["Hex", "Round"],
                input_type="single_select",
                asked_from="supplier",
                allow_custom=False,
            ),
            SpecField(
                key="diameter",
                label="Diameter",
                question="Which diameter?",
                options=["M3", "M8"],
                input_type="single_select",
                asked_from="supplier",
                allow_custom=False,
            ),
            SpecField(
                key="quantity",
                label="Quantity",
                question="How many?",
                input_type="number",
                asked_from="buyer",
            ),
        ],
    )


def test_variant_normalization_is_deterministic_and_ignores_quantity() -> None:
    attributes = normalize_variant_attributes(
        {"diameter": "M8", "head_type": ["Round"], "quantity": "100"},
        {"diameter", "head_type", "quantity"},
    )

    assert attributes == {"diameter": ["M8"], "head_type": ["Round"]}
    assert variant_canonical_key("bolts", attributes) == variant_canonical_key(
        "bolts",
        {"head_type": ["Round"], "diameter": ["M8"]},
    )


def test_variant_rejects_unapproved_supplier_value() -> None:
    attributes = normalize_variant_attributes(
        {"head_type": "Oval"},
        {"head_type", "diameter"},
    )
    with pytest.raises(ValueError, match="approved values"):
        validate_variant_attributes(attributes, _template())


def test_variant_rejects_multiple_values_in_one_exact_row() -> None:
    with pytest.raises(ValueError, match="one value"):
        normalize_variant_attributes(
            {"head_type": ["Hex", "Round"], "diameter": "M3"},
            {"head_type", "diameter"},
        )


def test_variant_rejects_custom_value_when_global_schema_has_options() -> None:
    template = _template()
    template.fields[0].allow_custom = True
    attributes = normalize_variant_attributes(
        {"head_type": "Oval", "diameter": "M3"},
        {"head_type", "diameter"},
    )
    with pytest.raises(ValueError, match="approved values"):
        validate_variant_attributes(attributes, template)
