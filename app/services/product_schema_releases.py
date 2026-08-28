from datetime import UTC, datetime
from typing import Any

import httpx
import structlog
from fastapi.concurrency import run_in_threadpool
from google.auth.transport.requests import Request
from google.oauth2.id_token import fetch_id_token
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agentic.spec_templates import ProductTemplate
from app.core.config import settings
from app.models.product_spec import (
    ProductSchemaRelease,
    ProductSpecification,
    SupplierProductOffering,
)
from app.services.product_specifications import (
    canonical_schema_snapshot,
    get_template,
    publish_draft,
    save_draft,
    schema_release_sha256,
)


logger = structlog.get_logger(__name__)


class ProductSchemaReleaseUnavailable(RuntimeError):
    pass


def build_schema_release_payload(template: ProductTemplate) -> dict[str, Any]:
    return {
        "source_environment": "staging",
        "source_version": template.schema_version,
        "source_schema_sha256": schema_release_sha256(template),
        "schema_snapshot": template.snapshot(),
    }


def _field_map(snapshot: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not snapshot:
        return {}
    return {
        str(field.get("key") or ""): field
        for field in snapshot.get("fields") or []
        if isinstance(field, dict) and field.get("key")
    }


async def assess_production_schema_release(
    session: AsyncSession,
    payload: dict[str, Any],
) -> dict[str, Any]:
    snapshot = payload.get("schema_snapshot")
    source_version = int(payload.get("source_version") or 0)
    source_sha = str(payload.get("source_schema_sha256") or "")
    template = ProductTemplate.from_snapshot(snapshot)
    if not template or source_version < 1:
        raise ValueError("A published staging schema is required")
    actual_sha = schema_release_sha256(template)
    if not source_sha or source_sha != actual_sha:
        raise ValueError("Staging schema checksum does not match its snapshot")

    source_canonical = canonical_schema_snapshot(template)
    production_template = await get_template(session, template.product_key)
    production_canonical = (
        canonical_schema_snapshot(production_template) if production_template else None
    )
    production_sha = (
        schema_release_sha256(production_template) if production_template else None
    )
    existing_release = (
        await session.execute(
            select(ProductSchemaRelease).where(
                ProductSchemaRelease.source_environment == "staging",
                ProductSchemaRelease.product_key == template.product_key,
                ProductSchemaRelease.source_schema_sha256 == source_sha,
            )
        )
    ).scalar_one_or_none()
    source_fields = _field_map(source_canonical)
    production_fields = _field_map(production_canonical)
    added = sorted(set(source_fields) - set(production_fields))
    removed = sorted(set(production_fields) - set(source_fields))
    changed = sorted(
        key
        for key in set(source_fields) & set(production_fields)
        if source_fields[key] != production_fields[key]
    )

    spec = (
        await session.execute(
            select(ProductSpecification).where(
                ProductSpecification.product_key == template.product_key
            )
        )
    ).scalar_one_or_none()
    blockers: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    if spec and spec.draft_version and production_sha != source_sha:
        blockers.append(
            {
                "key": "production_draft",
                "message": "Production has an unpublished draft. Resolve it before pushing staging.",
            }
        )

    active_offerings = list(
        (
            await session.execute(
                select(SupplierProductOffering).where(
                    SupplierProductOffering.product_key == template.product_key,
                    SupplierProductOffering.is_active.is_(True),
                )
            )
        ).scalars()
    )
    required_capability_fields = {
        field.key
        for field in template.fields
        if field.is_active and field.key != "quantity"
    }
    incomplete = [
        offering
        for offering in active_offerings
        if required_capability_fields - set(offering.capabilities_json or {})
    ]
    if incomplete:
        warnings.append(
            {
                "key": "supplier_capability_coverage",
                "message": (
                    f"{len(incomplete)} active production supplier offering(s) need capability "
                    "review for this schema."
                ),
            }
        )
    if removed:
        warnings.append(
            {
                "key": "removed_fields",
                "message": f"Production field(s) will retire: {', '.join(removed)}",
            }
        )

    state = "current" if production_sha == source_sha else "missing" if not production_template else "changed"
    return {
        "ready": not blockers,
        "state": state,
        "candidate_status": existing_release.status if existing_release else None,
        "candidate_id": existing_release.id if existing_release else None,
        "product_key": template.product_key,
        "product_name": template.label,
        "source_version": source_version,
        "source_schema_sha256": source_sha,
        "production_version": production_template.schema_version if production_template else None,
        "production_schema_sha256": production_sha,
        "changes": {
            "added_fields": added,
            "removed_fields": removed,
            "changed_fields": changed,
        },
        "supplier_impact": {
            "active_offerings": len(active_offerings),
            "offerings_needing_review": len(incomplete),
        },
        "blockers": blockers,
        "warnings": warnings,
    }


async def apply_production_schema_release(
    session: AsyncSession,
    payload: dict[str, Any],
    *,
    released_by: str,
) -> tuple[ProductSchemaRelease, dict[str, Any]]:
    assessment = await assess_production_schema_release(session, payload)
    if assessment["blockers"]:
        raise ValueError(assessment["blockers"][0]["message"])

    source_sha = assessment["source_schema_sha256"]
    existing_release = (
        await session.execute(
            select(ProductSchemaRelease).where(
                ProductSchemaRelease.source_environment == "staging",
                ProductSchemaRelease.product_key == assessment["product_key"],
                ProductSchemaRelease.source_schema_sha256 == source_sha,
            )
        )
    ).scalar_one_or_none()
    if existing_release and assessment["state"] == "current":
        existing_release.status = "activated"
        assessment["candidate_status"] = "activated"
        assessment["candidate_id"] = existing_release.id
        assessment["production_version"] = existing_release.production_version
        assessment["production_schema_sha256"] = source_sha
        return existing_release, assessment

    template = ProductTemplate.from_snapshot(payload.get("schema_snapshot"))
    if not template:
        raise ValueError("Product schema snapshot is missing or invalid")

    release = existing_release or ProductSchemaRelease(
        source_environment="staging",
        product_key=assessment["product_key"],
        source_schema_sha256=source_sha,
    )
    release.source_version = assessment["source_version"]
    release.source_snapshot_json = payload["schema_snapshot"]
    if assessment["state"] == "current":
        production_template = await get_template(session, assessment["product_key"])
        spec = (
            await session.execute(
                select(ProductSpecification).where(
                    ProductSpecification.product_key == assessment["product_key"]
                )
            )
        ).scalar_one()
        release.production_specification_id = spec.id
        release.production_version = production_template.schema_version if production_template else None
        release.status = "activated"
        release.activated_by = released_by
        release.activated_at = datetime.now(UTC)
    else:
        release.status = "candidate"
        release.activated_by = None
        release.activated_at = None
    release.released_by = released_by
    release.released_at = datetime.now(UTC)
    if not existing_release:
        session.add(release)
    await session.flush()
    assessment["candidate_status"] = release.status
    assessment["candidate_id"] = release.id
    assessment["production_version"] = release.production_version
    if release.status == "activated":
        assessment["state"] = "current"
        assessment["production_schema_sha256"] = source_sha
    return release, assessment


async def activate_production_schema_release(
    session: AsyncSession,
    payload: dict[str, Any],
    *,
    activated_by: str,
) -> tuple[ProductSchemaRelease, dict[str, Any]]:
    assessment = await assess_production_schema_release(session, payload)
    if assessment["blockers"]:
        raise ValueError(assessment["blockers"][0]["message"])
    source_sha = assessment["source_schema_sha256"]
    release = (
        await session.execute(
            select(ProductSchemaRelease).where(
                ProductSchemaRelease.source_environment == "staging",
                ProductSchemaRelease.product_key == assessment["product_key"],
                ProductSchemaRelease.source_schema_sha256 == source_sha,
            )
        )
    ).scalar_one_or_none()
    if not release:
        raise ValueError("Create the production candidate before activating this schema")

    template = ProductTemplate.from_snapshot(payload.get("schema_snapshot"))
    if not template:
        raise ValueError("Product schema snapshot is missing or invalid")

    if assessment["state"] != "current":
        canonical = canonical_schema_snapshot(template)
        spec, _version = await save_draft(
            session,
            category_key=canonical["category_key"],
            product_key=canonical["product_key"],
            product_name=canonical["label"],
            aliases=canonical["aliases"],
            fields=canonical["fields"],
            source_summary=(
                f"Activated from staging schema v{assessment['source_version']} "
                f"({source_sha[:12]})."
            ),
        )
        production_template = await publish_draft(
            session,
            spec.id,
            published_by=activated_by,
        )
    else:
        production_template = await get_template(session, assessment["product_key"])
        spec = (
            await session.execute(
                select(ProductSpecification).where(
                    ProductSpecification.product_key == assessment["product_key"]
                )
            )
        ).scalar_one()
    if not production_template:
        raise ValueError("Production schema could not be activated")

    release.source_version = assessment["source_version"]
    release.source_snapshot_json = payload["schema_snapshot"]
    release.production_specification_id = spec.id
    release.production_version = production_template.schema_version
    release.status = "activated"
    release.activated_by = activated_by
    release.activated_at = datetime.now(UTC)
    await session.flush()
    assessment["state"] = "current"
    assessment["candidate_status"] = "activated"
    assessment["candidate_id"] = release.id
    assessment["production_version"] = release.production_version
    assessment["production_schema_sha256"] = source_sha
    return release, assessment


async def _production_request(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    if settings.app_env != "staging":
        raise ProductSchemaReleaseUnavailable(
            "Production schema releases can only be initiated from staging"
        )
    base_url = settings.production_backend_url.rstrip("/")
    if not base_url:
        raise ProductSchemaReleaseUnavailable("The production backend URL is not configured")
    try:
        token = await run_in_threadpool(fetch_id_token, Request(), base_url)
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
            response = await client.post(
                f"{base_url}/api/v1/internal/product-schema-releases/{path}",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )
        if response.status_code in {409, 422}:
            raise ValueError(response.json().get("detail") or "Production rejected the schema")
        response.raise_for_status()
        return response.json()
    except ValueError:
        raise
    except Exception as exc:
        logger.warning("production_schema_release_unavailable", path=path, error=str(exc))
        raise ProductSchemaReleaseUnavailable(
            "Production could not validate the schema. Try again before releasing."
        ) from exc


async def preview_schema_release_in_production(template: ProductTemplate) -> dict[str, Any]:
    return await _production_request("preview", build_schema_release_payload(template))


async def push_schema_release_to_production(template: ProductTemplate) -> dict[str, Any]:
    return await _production_request("apply", build_schema_release_payload(template))


async def activate_schema_release_in_production(template: ProductTemplate) -> dict[str, Any]:
    return await _production_request("activate", build_schema_release_payload(template))
