from unittest.mock import AsyncMock, MagicMock

import pytest

from app.agentic.spec_templates import ProductTemplate, SpecField
from app.models.product_spec import (
    ProductSchemaRelease,
    ProductSpecification,
    SupplierProductOffering,
)
from app.services import product_schema_releases
from app.services.product_specifications import schema_release_sha256


def _template(*, version: int, include_finish: bool = False) -> ProductTemplate:
    fields = [
        SpecField(key="diameter", label="Diameter", question="What diameter?"),
        SpecField(key="quantity", label="Quantity", question="How many?", input_type="number"),
    ]
    if include_finish:
        fields.insert(1, SpecField(key="finish", label="Finish", question="What finish?"))
    return ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        required_fields=[field.key for field in fields],
        fields=fields,
        schema_version=version,
        schema_status="published",
    )


def _result(*, scalar=None, scalars=None) -> MagicMock:
    result = MagicMock()
    result.scalar_one_or_none.return_value = scalar
    result.scalars.return_value = scalars or []
    return result


@pytest.mark.asyncio
async def test_release_preview_treats_same_semantic_schema_as_current(monkeypatch) -> None:
    staging = _template(version=8)
    production = _template(version=3)
    session = AsyncMock()
    session.execute.side_effect = [_result(scalar=None), _result(scalars=[])]
    monkeypatch.setattr(
        product_schema_releases,
        "get_template",
        AsyncMock(return_value=production),
    )

    assessment = await product_schema_releases.assess_production_schema_release(
        session,
        product_schema_releases.build_schema_release_payload(staging),
    )

    assert assessment["ready"] is True
    assert assessment["state"] == "current"
    assert assessment["source_schema_sha256"] == schema_release_sha256(production)
    assert assessment["changes"] == {
        "added_fields": [],
        "removed_fields": [],
        "changed_fields": [],
    }


@pytest.mark.asyncio
async def test_release_preview_reports_schema_diff_and_supplier_impact(monkeypatch) -> None:
    staging = _template(version=4, include_finish=True)
    production = _template(version=2)
    spec = ProductSpecification(
        category_key="fasteners",
        product_key="bolts",
        product_name="Bolts",
        draft_version=None,
    )
    offering = SupplierProductOffering(
        supplier_id="11111111-1111-4111-8111-111111111111",
        catalog_product_id="hex-bolts",
        product_key="bolts",
        product_name="Hex bolts",
        capabilities_json={"diameter": ["M8"]},
        is_active=True,
    )
    session = AsyncMock()
    session.execute.side_effect = [_result(scalar=spec), _result(scalars=[offering])]
    monkeypatch.setattr(
        product_schema_releases,
        "get_template",
        AsyncMock(return_value=production),
    )

    assessment = await product_schema_releases.assess_production_schema_release(
        session,
        product_schema_releases.build_schema_release_payload(staging),
    )

    assert assessment["ready"] is True
    assert assessment["state"] == "changed"
    assert assessment["changes"]["added_fields"] == ["finish"]
    assert assessment["supplier_impact"]["offerings_needing_review"] == 1
    assert assessment["warnings"][0]["key"] == "supplier_capability_coverage"


@pytest.mark.asyncio
async def test_release_preview_blocks_when_production_has_an_unpublished_draft(monkeypatch) -> None:
    staging = _template(version=4, include_finish=True)
    production = _template(version=2)
    spec = ProductSpecification(
        category_key="fasteners",
        product_key="bolts",
        product_name="Bolts",
        draft_version=3,
    )
    session = AsyncMock()
    session.execute.side_effect = [_result(scalar=spec), _result(scalars=[])]
    monkeypatch.setattr(
        product_schema_releases,
        "get_template",
        AsyncMock(return_value=production),
    )

    assessment = await product_schema_releases.assess_production_schema_release(
        session,
        product_schema_releases.build_schema_release_payload(staging),
    )

    assert assessment["ready"] is False
    assert assessment["blockers"][0]["key"] == "production_draft"


def test_release_rejects_tampered_snapshot() -> None:
    staging = _template(version=4)
    payload = product_schema_releases.build_schema_release_payload(staging)
    payload["schema_snapshot"]["label"] = "Tampered"

    with pytest.raises(ValueError, match="checksum"):
        # Validation happens before any database query.
        import asyncio

        asyncio.run(
            product_schema_releases.assess_production_schema_release(
                AsyncMock(),
                payload,
            )
        )


@pytest.mark.asyncio
async def test_existing_release_is_reapplied_when_production_drifted(monkeypatch) -> None:
    staging = _template(version=8, include_finish=True)
    production = _template(version=5, include_finish=True)
    payload = product_schema_releases.build_schema_release_payload(staging)
    specification = ProductSpecification(
        id="11111111-1111-4111-8111-111111111111",
        category_key="fasteners",
        product_key="bolts",
        product_name="Bolts",
    )
    existing = ProductSchemaRelease(
        source_environment="staging",
        product_key="bolts",
        source_version=8,
        source_schema_sha256=payload["source_schema_sha256"],
        source_snapshot_json=payload["schema_snapshot"],
        production_specification_id=specification.id,
        production_version=3,
        status="applied",
    )
    assessment = {
        "ready": True,
        "state": "changed",
        "product_key": "bolts",
        "product_name": "Bolts",
        "source_version": 8,
        "source_schema_sha256": payload["source_schema_sha256"],
        "production_version": 4,
        "production_schema_sha256": "different",
        "changes": {"added_fields": [], "removed_fields": [], "changed_fields": ["finish"]},
        "supplier_impact": {"active_offerings": 0, "offerings_needing_review": 0},
        "blockers": [],
        "warnings": [],
    }
    session = AsyncMock()
    session.execute.return_value = _result(scalar=existing)
    monkeypatch.setattr(
        product_schema_releases,
        "assess_production_schema_release",
        AsyncMock(return_value=assessment),
    )
    monkeypatch.setattr(
        product_schema_releases,
        "save_draft",
        AsyncMock(return_value=(specification, MagicMock())),
    )
    publish = AsyncMock(return_value=production)
    monkeypatch.setattr(product_schema_releases, "publish_draft", publish)

    release, returned_assessment = await product_schema_releases.apply_production_schema_release(
        session,
        payload,
        released_by="admin",
    )

    publish.assert_awaited_once()
    assert release is existing
    assert release.production_version == 5
    assert returned_assessment["state"] == "changed"
