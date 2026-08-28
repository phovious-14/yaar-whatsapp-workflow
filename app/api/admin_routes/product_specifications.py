"""Admin endpoints for managed product-specification schemas."""

from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin_routes.shared import audit_admin, check_admin_auth
from app.core.config import settings
from app.core.database import get_session


router = APIRouter()
_audit_admin = audit_admin


class ProductSpecificationDraftPayload(BaseModel):
    category_key: Literal["fasteners"] = "fasteners"
    product_key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,79}$")
    product_name: str = Field(min_length=2, max_length=180)
    aliases: list[str] = Field(default_factory=list, max_length=100)
    fields: list[dict[str, Any]] = Field(min_length=1, max_length=100)
    source_summary: str | None = Field(default=None, max_length=2000)


class GenerateSpecificationFromResourcePayload(BaseModel):
    product_key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,79}$")
    product_name: str = Field(min_length=2, max_length=180)
    aliases: list[str] = Field(default_factory=list, max_length=100)


class PreviewSpecificationPayload(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)


class PushSpecificationToProductionPayload(BaseModel):
    confirm_tested: bool = False


@router.get("/admin/api/product-specifications/import-template")
async def download_product_specification_import_template(
    authenticated: bool = Depends(check_admin_auth),
):
    content = (
        "category_key,product_key,product_name,product_aliases,field_key,label,question,"
        "requirement_level,input_type,unit_type,options,allow_custom,allow_unknown\n"
        "fasteners,bolts,Bolts,bolt|hex bolt,diameter,Thread diameter,"
        "What thread diameter do you need?,required,single_select,metric_thread,"
        "M6|M8|M10,true,false\n"
    )
    return PlainTextResponse(
        content,
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="yaar-fastener-spec-template.csv"'},
    )


@router.post("/admin/api/product-specifications/seed-fasteners")
async def seed_fastener_product_specifications(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import seed_fastener_drafts

    try:
        items = await seed_fastener_drafts(session)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(session, "fastener_spec_drafts_seeded", "product_specification", "catalog", {"count": len(items)})
    await session.commit()
    return {"status": "success", "count": len(items), "items": items}


@router.post("/admin/api/product-specifications/resources")
async def upload_product_specification_resource(
    file: UploadFile = File(...),
    product_specification_id: str | None = Form(default=None),
    source_url: str | None = Form(default=None),
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.models.product_spec import ProductSpecification
    from app.services.product_specifications import MAX_RESOURCE_BYTES, store_resource

    if product_specification_id and not await session.get(ProductSpecification, product_specification_id):
        raise HTTPException(status_code=404, detail="Product specification not found")
    content = await file.read(MAX_RESOURCE_BYTES + 1)
    if len(content) > MAX_RESOURCE_BYTES:
        raise HTTPException(status_code=413, detail="Resource must be 5 MB or smaller")
    try:
        resource = await store_resource(
            session,
            content=content,
            file_name=file.filename or "reference.txt",
            mime_type=file.content_type,
            product_specification_id=product_specification_id,
            source_url=source_url,
        )
    except (ValueError, OSError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(
        session,
        "product_spec_resource_uploaded",
        "product_specification_resource",
        resource.id,
        {"file_name": resource.file_name, "product_specification_id": product_specification_id},
    )
    await session.commit()
    return {
        "status": "success",
        "resource": {
            "id": resource.id,
            "file_name": resource.file_name,
            "mime_type": resource.mime_type,
            "parse_status": resource.parse_status,
            "product_specification_id": resource.product_specification_id,
        },
    }


@router.post("/admin/api/product-specifications/resources/{resource_id}/import")
async def import_structured_product_specification_resource(
    resource_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.models.product_spec import ProductSpecificationResource
    from app.services.product_specifications import save_draft, structured_schemas_from_resource

    resource = await session.get(ProductSpecificationResource, resource_id, with_for_update=True)
    if not resource:
        raise HTTPException(status_code=404, detail="Specification resource not found")
    try:
        schemas = structured_schemas_from_resource(resource)
        if not schemas:
            raise ValueError("The resource does not contain any product specifications")
        items = []
        # A multi-product resource is one operation: never keep the early drafts
        # when a later row is invalid.
        async with session.begin_nested():
            for schema in schemas:
                spec, version = await save_draft(
                    session,
                    category_key=schema.get("category_key") or "fasteners",
                    product_key=schema["product_key"],
                    product_name=schema.get("product_name") or schema.get("label") or schema["product_key"].replace("_", " ").title(),
                    aliases=schema.get("aliases") or [],
                    fields=schema.get("fields") or [],
                    source_summary=f"Draft imported from {resource.file_name or 'external resource'}.",
                )
                if len(schemas) == 1:
                    resource.product_specification_id = spec.id
                    resource.version_id = version.id
                items.append({"id": spec.id, "product_key": spec.product_key, "draft_version": version.version_number})
        resource.parse_status = "draft_created"
        resource.parse_error = None
    except (KeyError, TypeError, ValueError) as error:
        resource.parse_status = "failed"
        resource.parse_error = str(error)[:2000]
        await session.commit()
        raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(session, "product_spec_resource_imported", "product_specification_resource", resource.id, {"draft_count": len(items)})
    await session.commit()
    return {"status": "success", "count": len(items), "items": items}


@router.post("/admin/api/product-specifications/resources/{resource_id}/generate-draft")
async def generate_product_specification_draft_from_resource(
    resource_id: str,
    data: GenerateSpecificationFromResourcePayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.agentic.adk_adapter import is_live_agent_enabled, load_google_adk_agent_class, run_adk_agent
    from app.agentic.research_agent import ResearchSpecificationOutput
    from app.models.product_spec import ProductSpecificationResource
    from app.services.product_specifications import save_draft

    resource = await session.get(ProductSpecificationResource, resource_id, with_for_update=True)
    if not resource:
        raise HTTPException(status_code=404, detail="Specification resource not found")
    if not is_live_agent_enabled():
        raise HTTPException(status_code=503, detail="AI draft generation is not enabled in this environment")
    Agent = load_google_adk_agent_class()
    agent = Agent(
        name="yaar_admin_fastener_spec_research",
        model=settings.gemini_model,
        instruction=(
            "Extract a complete fastener purchasing specification schema from the supplied reference. "
            "Do not invent standards or option values absent from the reference. Extract every purchasing field the reference defines. "
            "Every extracted field needs a precise buyer-facing question and is required by default; an admin may relax it later. "
            "Quantity must be required. Return only the output schema."
        ),
        output_schema=ResearchSpecificationOutput,
    )
    try:
        result = await run_adk_agent(
            agent,
            f"Product: {data.product_name} ({data.product_key})\n\nReference:\n{resource.extracted_text[:50_000]}",
        )
    except Exception as error:
        resource.parse_status = "failed"
        resource.parse_error = f"AI draft generation failed: {error}"[:2000]
        await session.commit()
        raise HTTPException(status_code=502, detail="AI draft generation failed; the reference remains available for review") from error
    if not result:
        resource.parse_status = "failed"
        resource.parse_error = "The AI returned no specification schema"
        await session.commit()
        raise HTTPException(status_code=422, detail="The AI could not derive a specification schema from this resource")
    fields = []
    for index, field in enumerate(result.fields):
        raw = field.model_dump(mode="json")
        raw["requirement_level"] = "required"
        raw["display_order"] = index
        fields.append(raw)
    try:
        spec, version = await save_draft(
            session,
            category_key="fasteners",
            product_key=data.product_key,
            product_name=data.product_name,
            aliases=list(dict.fromkeys([*data.aliases, *(result.aliases or [])])),
            fields=fields,
            source_summary=f"AI-assisted draft from {resource.file_name or 'external reference'}; admin validation required.",
        )
    except ValueError as error:
        resource.parse_status = "failed"
        resource.parse_error = str(error)[:2000]
        await session.commit()
        raise HTTPException(status_code=422, detail=str(error)) from error
    resource.product_specification_id = spec.id
    resource.version_id = version.id
    resource.parse_status = "draft_created"
    resource.parse_error = None
    _audit_admin(session, "product_spec_ai_draft_generated", "product_specification", spec.id, {"resource_id": resource.id})
    await session.commit()
    return {"status": "success", "id": spec.id, "draft_version": version.version_number}


@router.get("/admin/api/product-specifications")
async def get_product_specifications(
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import list_specifications

    return await list_specifications(session)


@router.post("/admin/api/product-specifications")
async def create_product_specification_draft(
    data: ProductSpecificationDraftPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import save_draft

    try:
        spec, version = await save_draft(session, **data.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(session, "product_spec_draft_saved", "product_specification", spec.id, {"draft_version": version.version_number})
    await session.commit()
    return {"status": "success", "id": spec.id, "draft_version": version.version_number}


@router.get("/admin/api/product-specifications/{spec_id}")
async def get_product_specification_detail(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import specification_detail

    detail = await specification_detail(session, spec_id)
    if not detail:
        raise HTTPException(status_code=404, detail="Product specification not found")
    return detail


@router.put("/admin/api/product-specifications/{spec_id}/draft")
async def update_product_specification_draft(
    spec_id: str,
    data: ProductSpecificationDraftPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.models.product_spec import ProductSpecification
    from app.services.product_specifications import save_draft

    spec = await session.get(ProductSpecification, spec_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Product specification not found")
    if spec.product_key != data.product_key:
        raise HTTPException(status_code=409, detail="Product key cannot change after creation")
    try:
        spec, version = await save_draft(session, **data.model_dump())
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    _audit_admin(session, "product_spec_draft_updated", "product_specification", spec.id, {"draft_version": version.version_number})
    await session.commit()
    return {"status": "success", "id": spec.id, "draft_version": version.version_number}


@router.post("/admin/api/product-specifications/{spec_id}/preview")
async def preview_product_specification(
    spec_id: str,
    data: PreviewSpecificationPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.agentic.spec_templates import ProductSpecCatalog, build_spec_prompt
    from app.models.product_spec import ProductSpecification, ProductSpecificationVersion
    from app.services.product_specifications import version_to_template

    spec = await session.get(ProductSpecification, spec_id)
    if not spec:
        raise HTTPException(status_code=404, detail="Product specification not found")
    target_version = spec.draft_version or spec.published_version
    version = (
        await session.execute(
            select(ProductSpecificationVersion).where(
                ProductSpecificationVersion.product_specification_id == spec.id,
                ProductSpecificationVersion.version_number == target_version,
            )
        )
    ).scalar_one_or_none()
    if not version:
        raise HTTPException(status_code=404, detail="Specification version not found")
    template = await version_to_template(session, spec, version)
    plan = ProductSpecCatalog.from_templates([template]).plan_missing_specs(template, data.answers)
    return {"template": template.model_dump(mode="json"), "plan": plan.model_dump(mode="json"), "prompt": build_spec_prompt(plan)}


@router.post("/admin/api/product-specifications/{spec_id}/publish")
async def publish_product_specification(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import publish_draft

    try:
        template = await publish_draft(session, spec_id)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    _audit_admin(
        session,
        "product_spec_published",
        "product_specification",
        spec_id,
        {"schema_version": template.schema_version, "required_fields": template.required_fields},
    )
    await session.commit()
    return {"status": "success", "template": template.model_dump(mode="json")}


@router.post("/admin/api/product-specifications/{spec_id}/production/preview")
async def preview_product_specification_production_release(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.models.product_spec import ProductSpecification
    from app.services.product_schema_releases import (
        ProductSchemaReleaseUnavailable,
        preview_schema_release_in_production,
    )
    from app.services.product_specifications import get_template

    spec = await session.get(ProductSpecification, spec_id)
    if not spec or not spec.published_version or spec.status == "archived":
        raise HTTPException(status_code=409, detail="Publish this schema in staging before release")
    template = await get_template(session, spec.product_key, spec.published_version)
    if not template:
        raise HTTPException(status_code=404, detail="Published staging schema was not found")
    try:
        return await preview_schema_release_in_production(template)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProductSchemaReleaseUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/admin/api/product-specifications/{spec_id}/production/push")
async def push_product_specification_to_production(
    spec_id: str,
    data: PushSpecificationToProductionPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.models.product_spec import ProductSpecification
    from app.services.product_schema_releases import (
        ProductSchemaReleaseUnavailable,
        push_schema_release_to_production,
    )
    from app.services.product_specifications import get_template

    if not data.confirm_tested:
        raise HTTPException(status_code=422, detail="Confirm that mobile and WhatsApp flow tests passed")
    spec = await session.get(ProductSpecification, spec_id)
    if not spec or not spec.published_version or spec.status == "archived":
        raise HTTPException(status_code=409, detail="Publish this schema in staging before release")
    template = await get_template(session, spec.product_key, spec.published_version)
    if not template:
        raise HTTPException(status_code=404, detail="Published staging schema was not found")
    try:
        result = await push_schema_release_to_production(template)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProductSchemaReleaseUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    _audit_admin(
        session,
        "product_schema_pushed_to_production",
        "product_specification",
        spec.id,
        {
            "staging_version": template.schema_version,
            "production_version": result.get("production_version"),
            "schema_sha256": result.get("source_schema_sha256"),
        },
    )
    await session.commit()
    return result


@router.post("/admin/api/product-specifications/{spec_id}/production/activate")
async def activate_product_specification_in_production(
    spec_id: str,
    data: PushSpecificationToProductionPayload,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.models.product_spec import ProductSpecification
    from app.services.product_schema_releases import (
        ProductSchemaReleaseUnavailable,
        activate_schema_release_in_production,
    )
    from app.services.product_specifications import get_template

    if not data.confirm_tested:
        raise HTTPException(status_code=422, detail="Confirm that mobile and WhatsApp flow tests passed")
    spec = await session.get(ProductSpecification, spec_id)
    if not spec or not spec.published_version or spec.status == "archived":
        raise HTTPException(status_code=409, detail="Publish this schema in staging before activation")
    template = await get_template(session, spec.product_key, spec.published_version)
    if not template:
        raise HTTPException(status_code=404, detail="Published staging schema was not found")
    try:
        result = await activate_schema_release_in_production(template)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ProductSchemaReleaseUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    _audit_admin(
        session,
        "product_schema_activated_in_production",
        "product_specification",
        spec.id,
        {
            "staging_version": template.schema_version,
            "production_version": result.get("production_version"),
            "schema_sha256": result.get("source_schema_sha256"),
        },
    )
    await session.commit()
    return result


@router.post("/admin/api/product-specifications/{spec_id}/archive")
async def archive_product_specification(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import archive_specification

    try:
        spec = await archive_specification(session, spec_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    _audit_admin(session, "product_spec_archived", "product_specification", spec.id)
    await session.commit()
    return {"status": "success", "product_status": spec.status}


@router.post("/admin/api/product-specifications/{spec_id}/restore")
async def restore_product_specification(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import restore_specification

    try:
        spec = await restore_specification(session, spec_id)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    _audit_admin(session, "product_spec_restored", "product_specification", spec.id)
    await session.commit()
    return {"status": "success", "product_status": spec.status}


@router.delete("/admin/api/product-specifications/{spec_id}")
async def delete_product_specification(
    spec_id: str,
    session: AsyncSession = Depends(get_session),
    authenticated: bool = Depends(check_admin_auth),
):
    from app.services.product_specifications import delete_unused_specification

    try:
        await delete_unused_specification(session, spec_id)
    except ValueError as error:
        message = str(error)
        status_code = 404 if message == "Product specification not found" else 409
        raise HTTPException(status_code=status_code, detail=message) from error
    _audit_admin(session, "product_spec_deleted", "product_specification", spec_id)
    await session.commit()
    return {"status": "success"}

