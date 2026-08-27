import json

import pytest
from unittest.mock import AsyncMock

from app.agentic.spec_templates import ProductSpecCatalog, ProductTemplate, SpecField, build_spec_prompt
from app.models.product_spec import ProductSpecification, ProductSpecificationResource
from app.services import product_specifications
from app.services.fastener_spec_catalog import FASTENER_SPECIFICATIONS
from app.services.product_specifications import structured_schemas_from_resource, validate_schema


def test_every_curated_fastener_schema_requires_every_declared_field() -> None:
    for product in FASTENER_SPECIFICATIONS:
        fields = validate_schema(product["fields"])
        template = ProductTemplate(
            category_key="fasteners",
            product_key=product["product_key"],
            label=product["product_name"],
            aliases=product["aliases"],
            required_fields=[field["key"] for field in fields],
            fields=[SpecField(**field) for field in fields],
        )
        plan = ProductSpecCatalog.from_templates([template]).plan_missing_specs(template, {})

        assert plan.missing_fields == [field["key"] for field in fields]
        assert plan.total_fields == len(fields)
        assert "quantity" in plan.missing_fields


def test_conditional_field_only_blocks_when_rule_matches() -> None:
    template = ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        required_fields=["material", "grade", "quantity"],
        fields=[
            SpecField(key="material", label="Material", question="Material?"),
            SpecField(
                key="grade",
                label="Grade",
                question="Grade?",
                requirement_level="conditional",
                condition={"field": "material", "operator": "in", "values": ["Alloy Steel"]},
            ),
            SpecField(key="quantity", label="Quantity", question="Quantity?", input_type="number"),
        ],
    )
    catalog = ProductSpecCatalog.from_templates([template])

    mild_steel = catalog.plan_missing_specs(template, {"material": "Mild Steel", "quantity": 100})
    alloy_steel = catalog.plan_missing_specs(template, {"material": "Alloy Steel", "quantity": 100})

    assert mild_steel.ready is True
    assert alloy_steel.missing_fields == ["grade"]


def test_snapshot_preserves_published_question_contract() -> None:
    original = ProductTemplate(
        category_key="fasteners",
        product_key="nuts",
        label="Nuts",
        schema_version=3,
        required_fields=["diameter", "quantity"],
        fields=[
            SpecField(key="diameter", label="Diameter", question="What diameter?", options=["M8", "M10"]),
            SpecField(key="quantity", label="Quantity", question="How many?", input_type="number"),
        ],
    )
    pinned = ProductTemplate.from_snapshot(original.snapshot())

    assert pinned is not None
    assert pinned.schema_version == 3
    plan = ProductSpecCatalog.from_templates([pinned]).plan_missing_specs(pinned, {})
    assert build_spec_prompt(plan)["question"] == "What diameter?"


def test_schema_without_required_quantity_is_rejected() -> None:
    with pytest.raises(ValueError, match="Quantity"):
        validate_schema([
            {"key": "diameter", "label": "Diameter", "question": "What diameter?", "requirement_level": "required"}
        ])


def test_json_resource_creates_structured_draft_payload() -> None:
    payload = {
        "product_key": "nuts",
        "product_name": "Nuts",
        "category_key": "fasteners",
        "fields": [
            {"key": "diameter", "label": "Diameter", "question": "What diameter?"},
            {"key": "quantity", "label": "Quantity", "question": "How many?"},
        ],
    }
    resource = ProductSpecificationResource(
        source_type="upload",
        file_name="nuts.json",
        mime_type="application/json",
        content_sha256="a" * 64,
        extracted_text=json.dumps(payload),
    )

    assert structured_schemas_from_resource(resource) == [payload]


def test_not_sure_remains_missing_when_schema_disallows_it() -> None:
    template = ProductTemplate(
        category_key="fasteners",
        product_key="nuts",
        label="Nuts",
        required_fields=["diameter", "quantity"],
        fields=[
            SpecField(key="diameter", label="Diameter", question="Diameter?", allow_unknown=False),
            SpecField(key="quantity", label="Quantity", question="Quantity?", input_type="number"),
        ],
    )
    catalog = ProductSpecCatalog.from_templates([template])

    plan = catalog.plan_missing_specs(template, {"diameter": "not sure", "quantity": 10})

    assert plan.missing_fields == ["diameter"]
    with pytest.raises(ValueError, match="not sure"):
        catalog.validate_answer(template, "diameter", "not sure")

    template.fields[0].allow_unknown = True
    assert catalog.validate_answer(template, "diameter", "not sure") == "Not sure"


def test_multi_select_validates_and_canonicalizes_each_option() -> None:
    field = SpecField(
        key="finish",
        label="Finish",
        question="Which finishes?",
        input_type="multi_select",
        options=["Zinc plated", "Hot dip galvanized"],
        allow_custom=False,
    )
    template = ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        required_fields=["finish", "quantity"],
        fields=[field, SpecField(key="quantity", label="Quantity", question="Quantity?", input_type="number")],
    )
    catalog = ProductSpecCatalog.from_templates([template])

    assert catalog.validate_answer(template, "finish", "zinc plated|Hot dip galvanized") == [
        "Zinc plated",
        "Hot dip galvanized",
    ]
    with pytest.raises(ValueError, match="approved values"):
        catalog.validate_answer(template, "finish", ["Painted"])


def test_schema_rejects_invalid_condition_and_option_shapes() -> None:
    with pytest.raises(ValueError, match="cannot depend on itself"):
        validate_schema([
            {
                "key": "diameter",
                "label": "Diameter",
                "question": "Diameter?",
                "requirement_level": "conditional",
                "condition": {"field": "diameter", "operator": "present"},
            },
            {"key": "quantity", "label": "Quantity", "question": "Quantity?"},
        ])

    with pytest.raises(ValueError, match="options must be a list"):
        validate_schema([
            {"key": "diameter", "label": "Diameter", "question": "Diameter?", "options": "M8|M10"},
            {"key": "quantity", "label": "Quantity", "question": "Quantity?"},
        ])


def test_empty_structured_resource_is_rejected() -> None:
    resource = ProductSpecificationResource(
        source_type="upload",
        file_name="empty.json",
        mime_type="application/json",
        content_sha256="b" * 64,
        extracted_text="[]",
    )

    with pytest.raises(ValueError, match="does not contain"):
        structured_schemas_from_resource(resource)


@pytest.mark.asyncio
async def test_archive_and_restore_product_specification() -> None:
    spec = ProductSpecification(
        id="11111111-1111-4111-8111-111111111111",
        category_key="fasteners",
        product_key="bolts",
        product_name="Bolts",
        status="published",
        published_version=2,
    )
    session = AsyncMock()
    session.get.return_value = spec

    await product_specifications.archive_specification(session, spec.id)
    assert spec.status == "archived"

    await product_specifications.restore_specification(session, spec.id)
    assert spec.status == "published"


@pytest.mark.asyncio
async def test_referenced_product_cannot_be_permanently_deleted(monkeypatch) -> None:
    spec = ProductSpecification(
        id="22222222-2222-4222-8222-222222222222",
        category_key="fasteners",
        product_key="nuts",
        product_name="Nuts",
        status="archived",
        published_version=1,
    )
    session = AsyncMock()
    session.get.return_value = spec
    monkeypatch.setattr(
        product_specifications,
        "specification_usage",
        AsyncMock(return_value={
            "supplier_offering_count": 1,
            "inquiry_reference_count": 3,
            "can_delete": False,
        }),
    )

    with pytest.raises(ValueError, match="can only remain archived"):
        await product_specifications.delete_unused_specification(session, spec.id)
    session.delete.assert_not_awaited()


def test_schema_release_checksum_ignores_environment_local_version() -> None:
    template = ProductTemplate(
        category_key="fasteners",
        product_key="washers",
        label="Washers",
        required_fields=["size", "quantity"],
        fields=[
            SpecField(key="size", label="Size", question="What size?"),
            SpecField(key="quantity", label="Quantity", question="How many?", input_type="number"),
        ],
    )
    staging = template.model_copy(update={"schema_version": 7, "schema_status": "published"})
    production = template.model_copy(update={"schema_version": 3, "schema_status": "published"})

    assert product_specifications.schema_release_sha256(staging) == (
        product_specifications.schema_release_sha256(production)
    )
