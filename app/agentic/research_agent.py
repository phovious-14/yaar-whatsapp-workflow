from typing import Any

import structlog
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.agentic.adk_adapter import is_live_agent_enabled, load_google_adk_agent_class, run_adk_agent
from app.agentic.spec_templates import ProductTemplate, SpecField
from app.core.config import settings
from app.models.product_spec import ProductSpecification


logger = structlog.get_logger(__name__)


class ResearchSpecificationOutput(BaseModel):
    product_name: str = Field(description="Display name for the product")
    aliases: list[str] = Field(default_factory=list)
    required_fields: list[str] = Field(default_factory=list)
    optional_fields: list[str] = Field(default_factory=list)
    fields: list[SpecField] = Field(default_factory=list)

    @model_validator(mode="after")
    def normalize_research_output(self) -> "ResearchSpecificationOutput":
        self.required_fields = list(dict.fromkeys(self.required_fields))
        self.optional_fields = [key for key in dict.fromkeys(self.optional_fields) if key not in self.required_fields]
        deduplicated: list[SpecField] = []
        seen: set[str] = set()
        for field in self.fields:
            if field.key not in seen:
                deduplicated.append(field)
                seen.add(field.key)
        self.fields = deduplicated
        for key in [*self.required_fields, *self.optional_fields]:
            if key not in seen:
                label = key.replace("_", " ").title()
                self.fields.append(SpecField(key=key, label=label, question=f"What {label.lower()} do you need?"))
                seen.add(key)
        if "quantity" not in self.required_fields:
            self.required_fields.append("quantity")
        if "quantity" not in seen:
            self.fields.append(SpecField(key="quantity", label="Quantity", question="How many pieces do you need?", input_type="number", unit_type="pieces"))
        if not any(key != "quantity" for key in self.required_fields):
            raise ValueError("Research must return at least one identifying specification")
        return self


class HardwareResearchAgent:
    async def get_specification(self, session: AsyncSession, product_key: str, category_key: str | None = None) -> ProductTemplate | None:
        from app.services.product_specifications import get_template

        return await get_template(session, product_key)

    async def get_all_specifications(self, session: AsyncSession) -> list[ProductTemplate]:
        from app.services.product_specifications import get_published_templates

        return await get_published_templates(session)

    def _template_from_row(self, row: ProductSpecification) -> ProductTemplate:
        required_fields = list(row.required_fields or [])
        fields = [SpecField(**field) for field in (row.fields or [])]
        if required_fields == ["quantity"]:
            required_fields = ["specification", "quantity"]
            fields = [SpecField(key="specification", label="Product specification", question="Please share the size, material, grade, model, or other specification needed to identify this product."), *fields]
        return ProductTemplate(
            category_key=row.category_key,
            product_key=row.product_key,
            label=row.product_name,
            aliases=row.aliases or [],
            required_fields=required_fields,
            optional_fields=row.optional_fields or [],
            fields=fields,
            schema_version=row.published_version or 1,
            schema_status=row.status or "published",
        )

    async def import_specifications_from_external_source(self, session: AsyncSession, source_data: dict[str, Any] | list[dict[str, Any]]) -> None:
        if isinstance(source_data, dict) and "categories" in source_data:
            for category_key, category in source_data["categories"].items():
                for product_key, product in category.get("products", {}).items():
                    await self._save_import_draft(session, category_key, product_key, product)
            return
        items = source_data if isinstance(source_data, list) else [source_data]
        for item in items:
            if item.get("product_key"):
                await self._save_import_draft(session, item.get("category_key", "fasteners"), item["product_key"], item)

    async def adjust_specification_for_inquiry(self, session: AsyncSession, product_key: str, user_provided_keys: list[str]) -> None:
        logger.info("product_spec_runtime_adjustment_ignored", product_key=product_key, user_provided_keys=user_provided_keys)

    async def propose_specification(self, product_key: str, *, category_key: str = "fasteners", reference_text: str | None = None) -> ProductTemplate | None:
        if not is_live_agent_enabled():
            return None
        Agent = load_google_adk_agent_class()
        agent = Agent(
            name="hardware_spec_research_agent",
            model=settings.gemini_model,
            instruction=(
                "Propose a complete industrial purchasing specification schema. Extract only details supported "
                "by the supplied reference, keep optional fields optional, and never publish or route anything."
            ),
            output_schema=ResearchSpecificationOutput,
        )
        result = await run_adk_agent(agent, f"Product: {product_key}\nCategory: {category_key}\nReference:\n{(reference_text or '')[:50_000]}")
        if not result:
            return None
        for field in result.fields:
            field.requirement_level = "required" if field.key in result.required_fields else "optional"
        return ProductTemplate(
            category_key=category_key,
            product_key=product_key,
            label=result.product_name,
            aliases=result.aliases,
            required_fields=result.required_fields,
            optional_fields=result.optional_fields,
            fields=result.fields,
            schema_status="draft",
        )

    async def _research_new_product_spec(self, session: AsyncSession, product_key: str, category_key: str | None = None) -> ProductTemplate:
        proposal = await self.propose_specification(product_key, category_key=category_key or "fasteners")
        if proposal:
            return proposal
        label = product_key.replace("_", " ").title()
        if (category_key or "") == "fasteners":
            return ProductTemplate(
                category_key="fasteners",
                product_key=product_key,
                label=label,
                aliases=[product_key.replace("_", " ")],
                required_fields=["type_or_standard", "size", "material", "quantity"],
                fields=[
                    SpecField(key="type_or_standard", label="Type or standard", question="What fastener type or standard do you need?"),
                    SpecField(key="size", label="Size", question="What diameter and length or size do you need?"),
                    SpecField(key="material", label="Material", question="What material or grade do you need?"),
                    SpecField(key="quantity", label="Quantity", question="How many pieces do you need?", input_type="number"),
                ],
                schema_status="draft",
            )
        return ProductTemplate(
            category_key=category_key or "industrial_hardware",
            product_key=product_key,
            label=label,
            aliases=[product_key.replace("_", " ")],
            required_fields=["specification", "quantity"],
            fields=[
                SpecField(key="specification", label="Product specification", question="What exact specification do you need?"),
                SpecField(key="quantity", label="Quantity", question="How many pieces do you need?", input_type="number"),
            ],
            schema_status="draft",
        )

    async def _save_import_draft(self, session: AsyncSession, category_key: str, product_key: str, product: dict[str, Any]) -> None:
        from app.services.product_specifications import save_draft

        required = set(product.get("required_fields", []))
        optional = set(product.get("optional_fields", []))
        fields = []
        for order, raw in enumerate(product.get("fields", [])):
            field = raw.model_dump(mode="json") if hasattr(raw, "model_dump") else dict(raw)
            field["requirement_level"] = "required" if field.get("key") in required else "optional" if field.get("key") in optional else "required"
            field["display_order"] = order
            fields.append(field)
        await save_draft(
            session,
            category_key=category_key,
            product_key=product_key,
            product_name=product.get("label") or product.get("product_name") or product_key.replace("_", " ").title(),
            aliases=product.get("aliases", []),
            fields=fields,
            source_summary="Imported external specification. Admin review and publish required.",
        )
