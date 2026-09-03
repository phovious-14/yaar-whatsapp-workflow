from __future__ import annotations

from collections import defaultdict
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models.product_spec import ProductSpecification, SupplierCapabilityVariant, SupplierProductOffering
from app.models.user import Supplier
from app.services.fastener_catalog import FASTENER_PRODUCTS_BY_ID, product_names_from_ids
from app.services.product_specifications import get_template, schema_release_sha256


MAX_CAPABILITY_VALUES = 100
MAX_CAPABILITY_VALUE_LENGTH = 120


def normalize_capabilities(
    raw: dict[str, Any] | None,
    allowed_fields: set[str],
) -> dict[str, list[str]]:
    if not raw:
        return {}
    normalized: dict[str, list[str]] = {}
    for field_key, raw_values in raw.items():
        if field_key == "quantity":
            continue
        if field_key not in allowed_fields:
            raise ValueError(f"Unknown supplier capability field: {field_key}")
        values = raw_values if isinstance(raw_values, list) else [raw_values]
        cleaned = list(
            dict.fromkeys(
                str(value).strip()[:MAX_CAPABILITY_VALUE_LENGTH]
                for value in values
                if str(value).strip()
            )
        )
        if len(cleaned) > MAX_CAPABILITY_VALUES:
            raise ValueError(f"{field_key} supports at most {MAX_CAPABILITY_VALUES} values")
        if cleaned:
            normalized[field_key] = cleaned
    return normalized


def normalize_capabilities_for_update(
    raw: dict[str, Any] | None,
    allowed_fields: set[str],
    existing: dict[str, Any] | None,
) -> dict[str, list[str]]:
    """Validate current fields while preserving values from an older schema.

    A published schema can remove or rename a supplier field after an offering
    was saved. Editing another part of that supplier must not then fail or
    erase the historical capability. Brand-new unknown keys remain invalid.
    """
    raw = raw or {}
    existing = existing or {}
    submitted_unknown = set(raw) - allowed_fields - {"quantity"}
    existing_unknown = set(existing) - allowed_fields - {"quantity"}
    new_unknown = submitted_unknown - existing_unknown
    if new_unknown:
        raise ValueError(f"Unknown supplier capability field: {sorted(new_unknown)[0]}")

    current = normalize_capabilities(
        {key: value for key, value in raw.items() if key in allowed_fields},
        allowed_fields,
    )
    preserved = {
        key: list(value) if isinstance(value, list) else [str(value)]
        for key, value in existing.items()
        if key in existing_unknown and key in raw
    }
    return {**preserved, **current}


async def _specifications_by_key(
    session: AsyncSession,
    product_keys: set[str],
) -> dict[str, ProductSpecification]:
    if not product_keys:
        return {}
    rows = list(
        (
            await session.execute(
                select(ProductSpecification).where(ProductSpecification.product_key.in_(product_keys))
            )
        ).scalars()
    )
    return {row.product_key: row for row in rows}


async def sync_supplier_offerings(
    session: AsyncSession,
    supplier: Supplier,
    product_ids: list[str],
) -> list[SupplierProductOffering]:
    product_ids = list(dict.fromkeys(product_ids))
    product_names_from_ids(product_ids)
    definitions = {product_id: FASTENER_PRODUCTS_BY_ID[product_id] for product_id in product_ids}
    specs = await _specifications_by_key(
        session,
        {definition["specification_key"] for definition in definitions.values()},
    )
    existing_rows = list(
        (
            await session.execute(
                select(SupplierProductOffering).where(SupplierProductOffering.supplier_id == supplier.id)
            )
        ).scalars()
    )
    existing = {row.catalog_product_id: row for row in existing_rows}
    selected = set(product_ids)
    for row in existing_rows:
        if row.catalog_product_id not in selected:
            row.is_active = False

    active: list[SupplierProductOffering] = []
    for product_id, definition in definitions.items():
        product_key = definition["specification_key"]
        spec = specs.get(product_key)
        row = existing.get(product_id)
        if not row:
            row = SupplierProductOffering(
                supplier_id=supplier.id,
                catalog_product_id=product_id,
                product_key=product_key,
                product_name=definition["name"],
                capabilities_json={},
            )
            session.add(row)
        row.product_name = definition["name"]
        row.product_key = product_key
        row.product_specification_id = spec.id if spec else None
        row.schema_version = spec.published_version if spec and spec.published_version else None
        row.is_active = True
        active.append(row)
    await session.flush()
    return active


async def replace_supplier_offerings(
    session: AsyncSession,
    supplier: Supplier,
    items: list[dict[str, Any]],
    *,
    required_schema_releases: dict[str, str] | None = None,
) -> list[SupplierProductOffering]:
    product_ids = [str(item.get("catalog_product_id") or "") for item in items]
    if any(not product_id for product_id in product_ids):
        raise ValueError("Every supplier offering needs a catalog product")
    if len(product_ids) != len(set(product_ids)):
        raise ValueError("A supplier product can appear only once")
    rows = await sync_supplier_offerings(session, supplier, product_ids)
    rows_by_product = {row.catalog_product_id: row for row in rows}
    templates: dict[str, Any] = {}
    for row in rows:
        if row.product_key not in templates:
            templates[row.product_key] = await get_template(session, row.product_key)

    for item in items:
        row = rows_by_product[item["catalog_product_id"]]
        template = templates.get(row.product_key)
        if template:
            current_schema_sha256 = schema_release_sha256(template)
            required_schema_sha256 = (required_schema_releases or {}).get(
                row.catalog_product_id
            )
            if required_schema_sha256 and required_schema_sha256 != current_schema_sha256:
                raise ValueError(
                    f"Production schema is not the tested release for {row.product_name}"
                )
            allowed_fields = {
                field.key
                for field in template.fields
                if field.is_active and field.key != "quantity"
            }
            row.capabilities_json = normalize_capabilities_for_update(
                item.get("capabilities"),
                allowed_fields,
                row.capabilities_json,
            )
            row.schema_release_sha256 = current_schema_sha256
        row.notes = str(item.get("notes") or "").strip()[:2000] or None
        row.is_active = bool(item.get("is_active", True))
        flag_modified(row, "capabilities_json")

    active_rows = [row for row in rows if row.is_active]
    active_product_ids = [row.catalog_product_id for row in active_rows]
    custom_products = (supplier.metadata_json or {}).get("custom_products") or []
    supplier.products = [*product_names_from_ids(active_product_ids), *custom_products]
    supplier.metadata_json = {
        **(supplier.metadata_json or {}),
        "product_ids": active_product_ids,
        "product_keys": list(dict.fromkeys(row.product_key for row in active_rows)),
    }
    flag_modified(supplier, "products")
    flag_modified(supplier, "metadata_json")
    await session.flush()
    return rows


async def supplier_offering_details(
    session: AsyncSession,
    supplier: Supplier,
) -> list[dict[str, Any]]:
    rows = list(
        (
            await session.execute(
                select(SupplierProductOffering)
                .where(SupplierProductOffering.supplier_id == supplier.id)
                .order_by(SupplierProductOffering.product_name)
            )
        ).scalars()
    )
    if not rows:
        product_ids = (supplier.metadata_json or {}).get("product_ids") or []
        for product_id in product_ids:
            definition = FASTENER_PRODUCTS_BY_ID.get(product_id)
            if definition:
                rows.append(
                    SupplierProductOffering(
                        supplier_id=supplier.id,
                        catalog_product_id=product_id,
                        product_key=definition["specification_key"],
                        product_name=definition["name"],
                        capabilities_json={},
                        is_active=True,
                    )
                )

    specifications = await _specifications_by_key(session, {row.product_key for row in rows})
    variants_by_offering: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if rows:
        variant_rows = list(
            (
                await session.execute(
                    select(SupplierCapabilityVariant).where(
                        SupplierCapabilityVariant.supplier_product_offering_id.in_(
                            [row.id for row in rows if row.id]
                        ),
                        SupplierCapabilityVariant.is_active.is_(True),
                    )
                )
            ).scalars()
        )
        for variant in variant_rows:
            variants_by_offering[variant.supplier_product_offering_id].append(
                {
                    "id": variant.id,
                    "canonical_key": variant.canonical_key,
                    "attributes": variant.attributes_json or {},
                    "availability_status": variant.availability_status,
                    "stock_quantity": float(variant.stock_quantity) if variant.stock_quantity is not None else None,
                    "stock_unit": variant.stock_unit,
                    "schema_version": variant.schema_version,
                    "schema_release_sha256": variant.schema_release_sha256,
                    "is_active": variant.is_active,
                    "notes": variant.notes,
                }
            )
    templates: dict[str, Any] = {}
    output: list[dict[str, Any]] = []
    for row in rows:
        if row.product_key not in templates:
            templates[row.product_key] = await get_template(session, row.product_key)
        template = templates[row.product_key]
        specification = specifications.get(row.product_key)
        output.append(
            {
                "id": row.id,
                "catalog_product_id": row.catalog_product_id,
                "product_name": row.product_name,
                "product_key": row.product_key,
                "product_specification_id": row.product_specification_id,
                "schema_version": row.schema_version or (template.schema_version if template else None),
                "schema_release_sha256": row.schema_release_sha256,
                "schema_ready": bool(
                    template
                    and row.schema_release_sha256
                    and row.schema_release_sha256 == schema_release_sha256(template)
                ),
                "schema_status": specification.status if specification else "missing",
                "capabilities": row.capabilities_json or {},
                "variants": variants_by_offering.get(row.id, []),
                "is_active": row.is_active,
                "notes": row.notes,
                "fields": [
                    {
                        "key": field.key,
                        "label": field.label,
                        "input_type": field.input_type,
                        "unit_type": field.unit_type,
                        "options": field.options,
                    }
                    for field in (template.fields if template else [])
                    if field.is_active and field.key != "quantity"
                ],
            }
        )
    return output


async def matching_offerings_for_suppliers(
    session: AsyncSession,
    supplier_ids: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Return active offerings without merging different catalog products."""
    if not supplier_ids:
        return {}
    rows = list(
        (
            await session.execute(
                select(SupplierProductOffering).where(
                    SupplierProductOffering.supplier_id.in_(supplier_ids),
                    SupplierProductOffering.is_active.is_(True),
                )
            )
        ).scalars()
    )
    variants_by_offering: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if rows:
        variant_rows = list(
            (
                await session.execute(
                    select(SupplierCapabilityVariant).where(
                        SupplierCapabilityVariant.supplier_product_offering_id.in_([row.id for row in rows]),
                        SupplierCapabilityVariant.is_active.is_(True),
                    )
                )
            ).scalars()
        )
        for variant in variant_rows:
            variants_by_offering[variant.supplier_product_offering_id].append(
                {
                    "id": variant.id,
                    "canonical_key": variant.canonical_key,
                    "attributes": variant.attributes_json or {},
                    "availability_status": variant.availability_status,
                    "is_active": variant.is_active,
                }
            )
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[row.supplier_id].append(
            {
                "catalog_product_id": row.catalog_product_id,
                "product_key": row.product_key,
                "product_name": row.product_name,
                "capabilities": row.capabilities_json or {},
                "schema_version": row.schema_version,
                "schema_release_sha256": row.schema_release_sha256,
                "variants": variants_by_offering.get(row.id, []),
            }
        )
    return dict(grouped)
