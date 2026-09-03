from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.agentic.spec_templates import ProductTemplate
from app.models.product_spec import SupplierCapabilityVariant, SupplierProductOffering
from app.services.product_specifications import get_template, schema_release_sha256


MAX_VARIANTS = 500
MAX_ATTRIBUTE_VALUE_LENGTH = 120
VALID_AVAILABILITY_STATUSES = {"in_stock", "available_on_request", "out_of_stock"}


def normalize_variant_attributes(
    raw: dict[str, Any] | None,
    allowed_fields: set[str],
) -> dict[str, list[str]]:
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Every supplier capability variant needs at least one specification")
    normalized: dict[str, list[str]] = {}
    for field_key, raw_values in raw.items():
        key = str(field_key).strip()
        if key == "quantity":
            continue
        if key not in allowed_fields:
            raise ValueError(f"Unknown supplier capability field: {key}")
        values = raw_values if isinstance(raw_values, list) else [raw_values]
        cleaned = list(
            dict.fromkeys(
                str(value).strip()[:MAX_ATTRIBUTE_VALUE_LENGTH]
                for value in values
                if str(value).strip()
            )
        )
        if cleaned:
            if len(cleaned) > 1:
                raise ValueError(f"Each exact capability row must have one value for {key}")
            normalized[key] = sorted(cleaned, key=str.casefold)
    if not normalized:
        raise ValueError("Every supplier capability variant needs at least one specification")
    return dict(sorted(normalized.items()))


def variant_canonical_key(product_key: str, attributes: dict[str, list[str]]) -> str:
    return json.dumps(
        {"product_key": product_key, "attributes": attributes},
        sort_keys=True,
        separators=(",", ":"),
    )


def _supplier_fields(template: ProductTemplate) -> set[str]:
    fields = {
        field.key
        for field in template.fields
        if field.is_active and field.key != "quantity" and field.asked_from in {"supplier", "both"}
    }
    if fields:
        return fields
    return {
        field.key
        for field in template.fields
        if field.is_active and field.key != "quantity"
    }


def validate_variant_attributes(
    attributes: dict[str, list[str]],
    template: ProductTemplate,
) -> None:
    fields_by_key = {field.key: field for field in template.fields if field.is_active}
    for key, values in attributes.items():
        field = fields_by_key.get(key)
        if not field:
            raise ValueError(f"Unknown supplier capability field: {key}")
        if field.options and not field.allow_custom:
            approved = {option.casefold() for option in field.options}
            invalid = [value for value in values if value.casefold() not in approved]
            if invalid:
                raise ValueError(f"Choose only approved values for {field.label}")


def variant_to_dict(row: SupplierCapabilityVariant) -> dict[str, Any]:
    return {
        "id": row.id,
        "supplier_product_offering_id": row.supplier_product_offering_id,
        "catalog_product_id": None,
        "product_key": row.product_key,
        "schema_version": row.schema_version,
        "schema_release_sha256": row.schema_release_sha256,
        "canonical_key": row.canonical_key,
        "attributes": row.attributes_json or {},
        "availability_status": row.availability_status,
        "stock_quantity": float(row.stock_quantity) if isinstance(row.stock_quantity, Decimal) else row.stock_quantity,
        "stock_unit": row.stock_unit,
        "stock_verified_at": row.stock_verified_at.isoformat() if row.stock_verified_at else None,
        "source": row.source,
        "is_active": row.is_active,
        "notes": row.notes,
    }


async def list_supplier_capability_variants(
    session: AsyncSession,
    supplier_id: str,
    catalog_product_id: str | None = None,
    *,
    active_only: bool = False,
) -> list[dict[str, Any]]:
    statement = (
        select(SupplierCapabilityVariant, SupplierProductOffering.catalog_product_id)
        .join(
            SupplierProductOffering,
            SupplierProductOffering.id == SupplierCapabilityVariant.supplier_product_offering_id,
        )
        .where(SupplierCapabilityVariant.supplier_id == supplier_id)
        .order_by(SupplierCapabilityVariant.product_key, SupplierCapabilityVariant.canonical_key)
    )
    if catalog_product_id:
        statement = statement.where(SupplierProductOffering.catalog_product_id == catalog_product_id)
    if active_only:
        statement = statement.where(SupplierCapabilityVariant.is_active.is_(True))
    output = []
    for row, catalog_id in (await session.execute(statement)).all():
        item = variant_to_dict(row)
        item["catalog_product_id"] = catalog_id
        output.append(item)
    return output


async def replace_supplier_capability_variants(
    session: AsyncSession,
    supplier_id: str,
    catalog_product_id: str,
    variants: list[dict[str, Any]],
    *,
    schema_release_sha256_value: str | None = None,
) -> list[dict[str, Any]]:
    if len(variants) > MAX_VARIANTS:
        raise ValueError(f"A supplier product supports at most {MAX_VARIANTS} capability variants")
    offering = (
        await session.execute(
            select(SupplierProductOffering).where(
                SupplierProductOffering.supplier_id == supplier_id,
                SupplierProductOffering.catalog_product_id == catalog_product_id,
            )
        )
    ).scalar_one_or_none()
    if not offering:
        raise LookupError("Supplier product offering not found")
    template = await get_template(session, offering.product_key, offering.schema_version)
    if not template:
        raise ValueError(f"No active product schema is available for {offering.product_name}")
    current_hash = schema_release_sha256(template)
    if schema_release_sha256_value and schema_release_sha256_value != current_hash:
        raise ValueError("Capability variants must use the supplier product's current tested schema release")
    allowed_fields = _supplier_fields(template)
    required_fields = {
        field.key
        for field in template.fields
        if field.is_active
        and field.key in allowed_fields
        and field.requirement_level in {"required", "conditional"}
    }
    fields_by_key = {field.key: field for field in template.fields}
    normalized_rows: list[tuple[str, dict[str, list[str]], dict[str, Any]]] = []
    seen: set[str] = set()
    for item in variants:
        attributes = normalize_variant_attributes(item.get("attributes"), allowed_fields)
        validate_variant_attributes(attributes, template)
        missing_fields = sorted(required_fields - set(attributes))
        if missing_fields:
            labels = ", ".join(fields_by_key[key].label for key in missing_fields)
            raise ValueError(f"Complete the exact capability row before saving: {labels}")
        canonical_key = variant_canonical_key(offering.product_key, attributes)
        if canonical_key in seen:
            raise ValueError("Duplicate capability variants are not allowed")
        seen.add(canonical_key)
        availability = str(item.get("availability_status") or "in_stock").strip().lower()
        if availability not in VALID_AVAILABILITY_STATUSES:
            raise ValueError("Availability must be in_stock, available_on_request, or out_of_stock")
        quantity = item.get("stock_quantity")
        if quantity is not None and float(quantity) < 0:
            raise ValueError("Stock quantity cannot be negative")
        normalized_rows.append((canonical_key, attributes, item))

    existing = list(
        (
            await session.execute(
                select(SupplierCapabilityVariant).where(
                    SupplierCapabilityVariant.supplier_product_offering_id == offering.id
                )
            )
        ).scalars()
    )
    existing_by_key = {row.canonical_key: row for row in existing}
    for row in existing:
        row.is_active = False
    for canonical_key, attributes, item in normalized_rows:
        row = existing_by_key.get(canonical_key)
        if not row:
            row = SupplierCapabilityVariant(
                supplier_id=supplier_id,
                supplier_product_offering_id=offering.id,
                product_specification_id=offering.product_specification_id,
                product_key=offering.product_key,
                schema_version=offering.schema_version,
                schema_release_sha256=current_hash,
                canonical_key=canonical_key,
                attributes_json=attributes,
                availability_status="in_stock",
                source="admin",
                is_active=True,
            )
            session.add(row)
        row.product_specification_id = offering.product_specification_id
        row.product_key = offering.product_key
        row.schema_version = offering.schema_version
        row.schema_release_sha256 = current_hash
        row.attributes_json = attributes
        row.availability_status = str(item.get("availability_status") or "in_stock").strip().lower()
        row.stock_quantity = item.get("stock_quantity")
        row.stock_unit = str(item.get("stock_unit") or "").strip()[:80] or None
        row.source = str(item.get("source") or "admin").strip()[:80] or "admin"
        row.notes = str(item.get("notes") or "").strip()[:2000] or None
        row.is_active = True
        flag_modified(row, "attributes_json")
    await session.flush()
    return await list_supplier_capability_variants(
        session,
        supplier_id,
        catalog_product_id,
        active_only=True,
    )
