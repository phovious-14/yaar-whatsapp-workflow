import csv
import hashlib
import io
import json
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.agentic.spec_templates import ProductTemplate, SpecField
from app.models.product_spec import (
    ProductSpecification,
    ProductSpecificationField,
    ProductSpecificationResource,
    ProductSpecificationVersion,
    SupplierProductOffering,
)
from app.models.inquiry import Inquiry
from app.services.fastener_spec_catalog import FASTENER_SPECIFICATIONS


FIELD_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,79}$")
ALLOWED_INPUT_TYPES = {"text", "number", "single_select", "multi_select"}
ALLOWED_REQUIREMENTS = {"required", "conditional", "optional"}
ALLOWED_AUDIENCES = {"buyer", "supplier", "both"}
ALLOWED_CONDITION_OPERATORS = {"equals", "not_equals", "in", "not_in", "present", "not_present"}
MAX_RESOURCE_BYTES = 5 * 1024 * 1024


def canonical_schema_snapshot(value: ProductTemplate | dict[str, Any]) -> dict[str, Any]:
    """Return the environment-independent payload used as a release identity."""
    template = value if isinstance(value, ProductTemplate) else ProductTemplate.from_snapshot(value)
    if not template or template.category_key != "fasteners":
        raise ValueError("Product schema snapshot is missing or invalid")
    fields = validate_schema([field.model_dump(mode="json") for field in template.fields])
    return {
        "category_key": template.category_key,
        "product_key": template.product_key,
        "label": template.label,
        "aliases": list(template.aliases),
        "required_fields": [
            field["key"]
            for field in fields
            if field["is_active"] and field["requirement_level"] in {"required", "conditional"}
        ],
        "optional_fields": [
            field["key"]
            for field in fields
            if field["is_active"] and field["requirement_level"] == "optional"
        ],
        "fields": fields,
    }


def schema_release_sha256(value: ProductTemplate | dict[str, Any]) -> str:
    payload = canonical_schema_snapshot(value)
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def normalize_field(raw: dict[str, Any], order: int) -> dict[str, Any]:
    key = str(raw.get("key") or raw.get("field_key") or "").strip().lower().replace(" ", "_")
    if not FIELD_KEY_PATTERN.fullmatch(key):
        raise ValueError(f"Invalid field key: {key or '(empty)'}")
    label = str(raw.get("label") or key.replace("_", " ").title()).strip()
    question = str(raw.get("question") or f"What {label.lower()} do you need?").strip()
    if not label or not question:
        raise ValueError(f"{key} requires a label and buyer question")
    requirement = str(raw.get("requirement_level") or "required")
    if requirement not in ALLOWED_REQUIREMENTS:
        raise ValueError(f"Invalid requirement level for {key}")
    input_type = str(raw.get("input_type") or ("single_select" if raw.get("options") else "text"))
    if input_type not in ALLOWED_INPUT_TYPES:
        raise ValueError(f"Invalid input type for {key}")
    audience = str(raw.get("asked_from") or "buyer")
    if audience not in ALLOWED_AUDIENCES:
        raise ValueError(f"Invalid audience for {key}")
    raw_options = raw.get("options") or raw.get("options_json") or []
    if not isinstance(raw_options, list):
        raise ValueError(f"{key} options must be a list")
    options = [str(value).strip() for value in raw_options if str(value).strip()]
    if len(options) != len({value.casefold() for value in options}):
        raise ValueError(f"{key} contains duplicate options")
    raw_condition = raw.get("condition") or raw.get("condition_json") or {}
    if not isinstance(raw_condition, dict):
        raise ValueError(f"{key} condition must be an object")
    condition = dict(raw_condition)
    if requirement == "conditional" and not condition.get("field"):
        raise ValueError(f"Conditional field {key} needs a condition source field")
    if condition and condition.get("operator", "equals") not in ALLOWED_CONDITION_OPERATORS:
        raise ValueError(f"Conditional field {key} uses an unsupported operator")
    for json_key in ("aliases", "validation"):
        raw_value = raw.get(json_key) or raw.get(f"{json_key}_json") or {}
        if not isinstance(raw_value, dict):
            raise ValueError(f"{key} {json_key} must be an object")
    return {
        "key": key,
        "label": label[:160],
        "question": question[:1000],
        "requirement_level": requirement,
        "display_order": int(raw.get("display_order", order)),
        "input_type": input_type,
        "unit_type": str(raw.get("unit_type") or "").strip()[:80] or None,
        "options": options[:100],
        "aliases": dict(raw.get("aliases") or raw.get("aliases_json") or {}),
        "validation": dict(raw.get("validation") or raw.get("validation_json") or {}),
        "condition": condition,
        "allow_custom": bool(raw.get("allow_custom", True)),
        "allow_unknown": bool(raw.get("allow_unknown", False)),
        "asked_from": audience,
        "is_active": bool(raw.get("is_active", True)),
    }


def validate_schema(fields: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(fields, list) or any(not isinstance(field, dict) for field in fields):
        raise ValueError("Specification fields must be a list of objects")
    normalized = [normalize_field(field, index) for index, field in enumerate(fields)]
    keys = [field["key"] for field in normalized]
    if len(keys) != len(set(keys)):
        raise ValueError("Specification field keys must be unique")
    required = [field for field in normalized if field["is_active"] and field["requirement_level"] in {"required", "conditional"}]
    if not required:
        raise ValueError("A product needs at least one required specification")
    if "quantity" not in {field["key"] for field in required}:
        raise ValueError("Quantity must remain a required buyer specification")
    for field in normalized:
        condition_key = field["condition"].get("field")
        if condition_key and condition_key not in keys:
            raise ValueError(f"{field['key']} depends on unknown field {condition_key}")
        if condition_key == field["key"]:
            raise ValueError(f"{field['key']} cannot depend on itself")
    return sorted(normalized, key=lambda field: field["display_order"])


def _field_dict(row: ProductSpecificationField) -> dict[str, Any]:
    return {
        "id": row.id,
        "key": row.field_key,
        "label": row.label,
        "question": row.question,
        "requirement_level": row.requirement_level,
        "display_order": row.display_order,
        "input_type": row.input_type,
        "unit_type": row.unit_type,
        "options": row.options_json or [],
        "aliases": row.aliases_json or {},
        "validation": row.validation_json or {},
        "condition": row.condition_json or {},
        "allow_custom": row.allow_custom,
        "allow_unknown": row.allow_unknown,
        "asked_from": row.asked_from,
        "is_active": row.is_active,
    }


async def _version_fields(session: AsyncSession, version_id: str) -> list[ProductSpecificationField]:
    return list(
        (
            await session.execute(
                select(ProductSpecificationField)
                .where(ProductSpecificationField.version_id == version_id)
                .order_by(ProductSpecificationField.display_order, ProductSpecificationField.created_at)
            )
        ).scalars()
    )


async def version_to_template(
    session: AsyncSession,
    spec: ProductSpecification,
    version: ProductSpecificationVersion,
) -> ProductTemplate:
    rows = await _version_fields(session, version.id)
    fields = [SpecField(**_field_dict(row)) for row in rows if row.is_active]
    required = [field.key for field in fields if field.requirement_level in {"required", "conditional"}]
    optional = [field.key for field in fields if field.requirement_level == "optional"]
    return ProductTemplate(
        category_key=spec.category_key,
        product_key=spec.product_key,
        label=version.product_name,
        aliases=version.aliases or [],
        required_fields=required,
        optional_fields=optional,
        fields=fields,
        schema_version=version.version_number,
        schema_status=version.status,
    )


async def get_template(
    session: AsyncSession,
    product_key: str,
    version_number: int | None = None,
) -> ProductTemplate | None:
    spec = (
        await session.execute(
            select(ProductSpecification).where(ProductSpecification.product_key == product_key)
        )
    ).scalar_one_or_none()
    if not spec or spec.status == "archived":
        return None
    target = version_number or spec.published_version
    if target:
        version = (
            await session.execute(
                select(ProductSpecificationVersion).where(
                    ProductSpecificationVersion.product_specification_id == spec.id,
                    ProductSpecificationVersion.version_number == target,
                )
            )
        ).scalar_one_or_none()
        if version:
            return await version_to_template(session, spec, version)
    return ProductTemplate(
        category_key=spec.category_key,
        product_key=spec.product_key,
        label=spec.product_name,
        aliases=spec.aliases or [],
        required_fields=spec.required_fields or [],
        optional_fields=spec.optional_fields or [],
        fields=[SpecField(**field) for field in (spec.fields or [])],
        schema_version=spec.published_version or 1,
    )


async def get_published_templates(session: AsyncSession) -> list[ProductTemplate]:
    specs = list(
        (
            await session.execute(
                select(ProductSpecification)
                .where(ProductSpecification.status == "published")
                .order_by(ProductSpecification.product_name)
            )
        ).scalars()
    )
    templates: list[ProductTemplate] = []
    for spec in specs:
        template = await get_template(session, spec.product_key)
        if template:
            templates.append(template)
    return templates


async def save_draft(
    session: AsyncSession,
    *,
    product_key: str,
    product_name: str,
    aliases: list[str],
    fields: list[dict[str, Any]],
    category_key: str = "fasteners",
    source_summary: str | None = None,
) -> tuple[ProductSpecification, ProductSpecificationVersion]:
    product_key = product_key.strip().lower().replace(" ", "_")
    if not FIELD_KEY_PATTERN.fullmatch(product_key):
        raise ValueError("Product key must be lowercase snake_case")
    if category_key != "fasteners":
        raise ValueError("This catalog currently accepts fastener products only")
    product_name = product_name.strip()
    if not product_name:
        raise ValueError("Product name is required")
    if not isinstance(aliases, list):
        raise ValueError("Product aliases must be a list")
    aliases = list(dict.fromkeys(str(alias).strip() for alias in aliases if str(alias).strip()))[:100]
    normalized_fields = validate_schema(fields)
    spec = (
        await session.execute(
            select(ProductSpecification)
            .where(ProductSpecification.product_key == product_key)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not spec:
        spec = ProductSpecification(
            category_key=category_key,
            product_key=product_key,
            product_name=product_name,
            aliases=aliases,
            required_fields=[],
            optional_fields=[],
            fields=[],
            status="draft",
            published_version=0,
        )
        session.add(spec)
        await session.flush()
    elif spec.status == "archived":
        raise ValueError("Restore the archived product specification before editing it")

    version: ProductSpecificationVersion | None = None
    if spec.draft_version:
        version = (
            await session.execute(
                select(ProductSpecificationVersion).where(
                    ProductSpecificationVersion.product_specification_id == spec.id,
                    ProductSpecificationVersion.version_number == spec.draft_version,
                    ProductSpecificationVersion.status == "draft",
                )
            )
        ).scalar_one_or_none()
    if not version:
        maximum = (
            await session.execute(
                select(func.max(ProductSpecificationVersion.version_number)).where(
                    ProductSpecificationVersion.product_specification_id == spec.id
                )
            )
        ).scalar_one_or_none() or 0
        version = ProductSpecificationVersion(
            product_specification_id=spec.id,
            version_number=maximum + 1,
            status="draft",
            product_name=product_name,
            aliases=aliases,
            source_summary=source_summary,
        )
        session.add(version)
        await session.flush()
        spec.draft_version = version.version_number
    else:
        version.product_name = product_name
        version.aliases = aliases
        version.source_summary = source_summary
        flag_modified(version, "aliases")
        await session.execute(
            delete(ProductSpecificationField).where(ProductSpecificationField.version_id == version.id)
        )

    for field in normalized_fields:
        session.add(
            ProductSpecificationField(
                version_id=version.id,
                field_key=field["key"],
                label=field["label"],
                question=field["question"],
                requirement_level=field["requirement_level"],
                display_order=field["display_order"],
                input_type=field["input_type"],
                unit_type=field["unit_type"],
                options_json=field["options"],
                aliases_json=field["aliases"],
                validation_json=field["validation"],
                condition_json=field["condition"],
                allow_custom=field["allow_custom"],
                allow_unknown=field["allow_unknown"],
                asked_from=field["asked_from"],
                is_active=field["is_active"],
            )
        )
    await session.flush()
    return spec, version


async def publish_draft(
    session: AsyncSession,
    spec_id: str,
    *,
    published_by: str = "admin",
) -> ProductTemplate:
    spec = await session.get(ProductSpecification, spec_id, with_for_update=True)
    if not spec or not spec.draft_version:
        raise ValueError("No draft specification is available to publish")
    if spec.status == "archived":
        raise ValueError("Restore the archived product specification before publishing it")
    version = (
        await session.execute(
            select(ProductSpecificationVersion).where(
                ProductSpecificationVersion.product_specification_id == spec.id,
                ProductSpecificationVersion.version_number == spec.draft_version,
                ProductSpecificationVersion.status == "draft",
            )
        )
    ).scalar_one_or_none()
    if not version:
        raise ValueError("The draft version no longer exists")
    rows = await _version_fields(session, version.id)
    normalized = validate_schema([_field_dict(row) for row in rows])
    now = datetime.now(UTC)
    await session.execute(
        ProductSpecificationVersion.__table__.update()
        .where(
            ProductSpecificationVersion.product_specification_id == spec.id,
            ProductSpecificationVersion.status == "published",
        )
        .values(status="archived", updated_at=now)
    )
    version.status = "published"
    version.published_at = now
    version.published_by = published_by
    spec.product_name = version.product_name
    spec.aliases = version.aliases or []
    spec.required_fields = [field["key"] for field in normalized if field["requirement_level"] in {"required", "conditional"} and field["is_active"]]
    spec.optional_fields = [field["key"] for field in normalized if field["requirement_level"] == "optional" and field["is_active"]]
    spec.fields = normalized
    spec.status = "published"
    spec.published_version = version.version_number
    spec.draft_version = None
    spec.published_at = now
    for attribute in ("aliases", "required_fields", "optional_fields", "fields"):
        flag_modified(spec, attribute)
    await session.flush()
    return await version_to_template(session, spec, version)


async def list_specifications(session: AsyncSession) -> list[dict[str, Any]]:
    supplier_count = (
        select(func.count(SupplierProductOffering.id))
        .where(SupplierProductOffering.product_specification_id == ProductSpecification.id)
        .correlate(ProductSpecification)
        .scalar_subquery()
    )
    inquiry_count = (
        select(func.count(Inquiry.id))
        .where(Inquiry.metadata_json["product_key"].astext == ProductSpecification.product_key)
        .correlate(ProductSpecification)
        .scalar_subquery()
    )
    rows = (
        await session.execute(
            select(
                ProductSpecification,
                supplier_count.label("supplier_offering_count"),
                inquiry_count.label("inquiry_reference_count"),
            ).order_by(ProductSpecification.product_name)
        )
    ).all()
    return [
        {
            "id": spec.id,
            "category_key": spec.category_key,
            "product_key": spec.product_key,
            "product_name": spec.product_name,
            "aliases": spec.aliases or [],
            "status": spec.status,
            "published_version": spec.published_version,
            "draft_version": spec.draft_version,
            "published_at": spec.published_at,
            "required_field_count": len(spec.required_fields or []),
            "updated_at": spec.updated_at,
            "supplier_offering_count": supplier_offering_count,
            "inquiry_reference_count": inquiry_reference_count,
            "can_delete": supplier_offering_count == 0 and inquiry_reference_count == 0,
        }
        for spec, supplier_offering_count, inquiry_reference_count in rows
    ]


async def specification_usage(
    session: AsyncSession,
    spec: ProductSpecification,
) -> dict[str, int | bool]:
    supplier_offering_count = (
        await session.execute(
            select(func.count(SupplierProductOffering.id)).where(
                SupplierProductOffering.product_specification_id == spec.id
            )
        )
    ).scalar_one()
    inquiry_reference_count = (
        await session.execute(
            select(func.count(Inquiry.id)).where(
                Inquiry.metadata_json["product_key"].astext == spec.product_key
            )
        )
    ).scalar_one()
    return {
        "supplier_offering_count": supplier_offering_count,
        "inquiry_reference_count": inquiry_reference_count,
        "can_delete": supplier_offering_count == 0 and inquiry_reference_count == 0,
    }


async def archive_specification(
    session: AsyncSession,
    spec_id: str,
) -> ProductSpecification:
    spec = await session.get(ProductSpecification, spec_id, with_for_update=True)
    if not spec:
        raise ValueError("Product specification not found")
    spec.status = "archived"
    await session.flush()
    return spec


async def restore_specification(
    session: AsyncSession,
    spec_id: str,
) -> ProductSpecification:
    spec = await session.get(ProductSpecification, spec_id, with_for_update=True)
    if not spec:
        raise ValueError("Product specification not found")
    if spec.status != "archived":
        raise ValueError("Only an archived product specification can be restored")
    spec.status = "published" if spec.published_version else "draft"
    await session.flush()
    return spec


async def delete_unused_specification(
    session: AsyncSession,
    spec_id: str,
) -> None:
    spec = await session.get(ProductSpecification, spec_id, with_for_update=True)
    if not spec:
        raise ValueError("Product specification not found")
    if spec.status != "archived":
        raise ValueError("Archive the product specification before permanently deleting it")
    usage = await specification_usage(session, spec)
    if not usage["can_delete"]:
        raise ValueError(
            "This product is referenced by supplier offerings or inquiry history and can only remain archived"
        )
    await session.delete(spec)
    await session.flush()


async def specification_detail(session: AsyncSession, spec_id: str) -> dict[str, Any] | None:
    spec = await session.get(ProductSpecification, spec_id)
    if not spec:
        return None
    versions = list(
        (
            await session.execute(
                select(ProductSpecificationVersion)
                .where(ProductSpecificationVersion.product_specification_id == spec.id)
                .order_by(ProductSpecificationVersion.version_number.desc())
            )
        ).scalars()
    )
    version_items = []
    for version in versions:
        fields = await _version_fields(session, version.id)
        version_items.append(
            {
                "id": version.id,
                "version_number": version.version_number,
                "status": version.status,
                "product_name": version.product_name,
                "aliases": version.aliases or [],
                "source_summary": version.source_summary,
                "published_at": version.published_at,
                "published_by": version.published_by,
                "fields": [_field_dict(field) for field in fields],
            }
        )
    resources = list(
        (
            await session.execute(
                select(ProductSpecificationResource)
                .where(ProductSpecificationResource.product_specification_id == spec.id)
                .order_by(ProductSpecificationResource.created_at.desc())
            )
        ).scalars()
    )
    usage = await specification_usage(session, spec)
    return {
        **(await _single_spec_summary(spec)),
        **usage,
        "versions": version_items,
        "resources": [
            {
                "id": resource.id,
                "source_type": resource.source_type,
                "file_name": resource.file_name,
                "mime_type": resource.mime_type,
                "source_url": resource.source_url,
                "parse_status": resource.parse_status,
                "parse_error": resource.parse_error,
                "created_at": resource.created_at,
            }
            for resource in resources
        ],
    }


async def _single_spec_summary(spec: ProductSpecification) -> dict[str, Any]:
    return {
        "id": spec.id,
        "category_key": spec.category_key,
        "product_key": spec.product_key,
        "product_name": spec.product_name,
        "aliases": spec.aliases or [],
        "status": spec.status,
        "published_version": spec.published_version,
        "draft_version": spec.draft_version,
        "published_at": spec.published_at,
        "updated_at": spec.updated_at,
    }


async def seed_fastener_drafts(session: AsyncSession) -> list[dict[str, Any]]:
    results = []
    for item in FASTENER_SPECIFICATIONS:
        spec, version = await save_draft(
            session,
            category_key="fasteners",
            product_key=item["product_key"],
            product_name=item["product_name"],
            aliases=item["aliases"],
            fields=item["fields"],
            source_summary="Yaar curated fastener baseline. Review and publish from admin.",
        )
        results.append({"id": spec.id, "product_key": spec.product_key, "draft_version": version.version_number})
    return results


def extract_resource_text(content: bytes, file_name: str, mime_type: str | None) -> str:
    if len(content) > MAX_RESOURCE_BYTES:
        raise ValueError("Resource must be 5 MB or smaller")
    suffix = file_name.lower().rsplit(".", 1)[-1] if "." in file_name else ""
    if suffix == "pdf" or mime_type == "application/pdf":
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(content))
        return "\n\n".join((page.extract_text() or "").strip() for page in reader.pages).strip()
    if suffix in {"json", "csv", "txt", "md"} or (mime_type or "").startswith("text/"):
        return content.decode("utf-8-sig")
    raise ValueError("Use a PDF, JSON, CSV, TXT, or Markdown resource")


async def store_resource(
    session: AsyncSession,
    *,
    content: bytes,
    file_name: str,
    mime_type: str | None,
    product_specification_id: str | None,
    source_url: str | None = None,
) -> ProductSpecificationResource:
    text = extract_resource_text(content, file_name, mime_type)
    if not text.strip():
        raise ValueError("No readable specification text was found in this resource")
    digest = hashlib.sha256(content).hexdigest()
    existing = (
        await session.execute(
            select(ProductSpecificationResource).where(
                ProductSpecificationResource.content_sha256 == digest,
                ProductSpecificationResource.product_specification_id == product_specification_id,
            )
        )
    ).scalar_one_or_none()
    if existing:
        return existing
    resource = ProductSpecificationResource(
        product_specification_id=product_specification_id,
        source_type="url" if source_url else "upload",
        file_name=file_name[:255],
        mime_type=(mime_type or "application/octet-stream")[:120],
        source_url=source_url,
        content_sha256=digest,
        extracted_text=text[:250_000],
        parse_status="ready",
        uploaded_by="admin",
    )
    session.add(resource)
    await session.flush()
    return resource


def structured_schemas_from_resource(resource: ProductSpecificationResource) -> list[dict[str, Any]]:
    name = (resource.file_name or "").lower()
    if name.endswith(".json"):
        payload = json.loads(resource.extracted_text)
        if isinstance(payload, dict) and "categories" in payload:
            output = []
            for category_key, category in payload["categories"].items():
                for product_key, product in category.get("products", {}).items():
                    output.append({"category_key": category_key, "product_key": product_key, **product})
            if not output:
                raise ValueError("JSON does not contain any product specifications")
            return output
        if isinstance(payload, list):
            if not payload:
                raise ValueError("JSON does not contain any product specifications")
            return payload
        if isinstance(payload, dict) and payload.get("product_key"):
            return [payload]
        raise ValueError("JSON must contain product_key, a product list, or categories")
    if name.endswith(".csv"):
        grouped: dict[str, dict[str, Any]] = {}
        for row in csv.DictReader(io.StringIO(resource.extracted_text)):
            product_key = (row.get("product_key") or "").strip()
            if not product_key:
                raise ValueError("Every CSV row needs product_key")
            product = grouped.setdefault(
                product_key,
                {
                    "category_key": row.get("category_key") or "fasteners",
                    "product_key": product_key,
                    "product_name": row.get("product_name") or product_key.replace("_", " ").title(),
                    "aliases": [value.strip() for value in (row.get("product_aliases") or "").split("|") if value.strip()],
                    "fields": [],
                },
            )
            product["fields"].append(
                {
                    "key": row.get("field_key"),
                    "label": row.get("label"),
                    "question": row.get("question"),
                    "requirement_level": row.get("requirement_level") or "required",
                    "input_type": row.get("input_type") or "text",
                    "unit_type": row.get("unit_type") or None,
                    "options": [value.strip() for value in (row.get("options") or "").split("|") if value.strip()],
                    "allow_custom": str(row.get("allow_custom") or "true").lower() == "true",
                    "allow_unknown": str(row.get("allow_unknown") or "false").lower() == "true",
                }
            )
        if not grouped:
            raise ValueError("CSV does not contain any product specifications")
        return list(grouped.values())
    raise ValueError("Only structured JSON or CSV can directly create drafts; PDFs and text remain review references")
