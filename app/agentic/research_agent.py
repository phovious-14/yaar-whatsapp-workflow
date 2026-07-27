from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
import structlog

from app.agentic.adk_adapter import is_live_agent_enabled, load_google_adk_agent_class, run_adk_agent
from app.agentic.spec_templates import ProductTemplate, SpecField
from app.models.product_spec import ProductSpecification
from app.core.config import settings

from pydantic import BaseModel, Field, model_validator

logger = structlog.get_logger(__name__)

class ResearchSpecificationOutput(BaseModel):
    product_name: str = Field(description="Display label/name for the product, e.g., Hydraulic Jacks")
    aliases: list[str] = Field(default_factory=list, description="Common aliases or singular/plural names")
    required_fields: list[str] = Field(default_factory=list, description="Keys of required fields that are absolutely necessary to identify/source the product")
    optional_fields: list[str] = Field(default_factory=list, description="Keys of optional fields")
    fields: list[SpecField] = Field(default_factory=list, description="Definitions for each field key, including key, label, question, and optional list of common options")

    @model_validator(mode="after")
    def merge_optional_into_required(self) -> "ResearchSpecificationOutput":
        if self.optional_fields:
            combined = list(self.required_fields or [])
            for f in (self.optional_fields or []):
                if f not in combined:
                    combined.append(f)
            self.required_fields = combined
            self.optional_fields = []

        deduplicated_fields: list[SpecField] = []
        seen: set[str] = set()
        for field in self.fields:
            if field.key not in seen:
                deduplicated_fields.append(field)
                seen.add(field.key)
        self.fields = deduplicated_fields

        for key in self.required_fields:
            if key not in seen:
                label = key.replace("_", " ").title()
                self.fields.append(
                    SpecField(
                        key=key,
                        label=label,
                        question=f"What {label.lower()} do you need?",
                    )
                )
                seen.add(key)

        if "quantity" not in self.required_fields:
            self.required_fields.append("quantity")
        if "quantity" not in seen:
            self.fields.append(
                SpecField(
                    key="quantity",
                    label="Quantity",
                    question="How many pieces do you need?",
                )
            )

        if not any(key != "quantity" for key in self.required_fields):
            raise ValueError("Research must return at least one identifying specification")
        return self


class HardwareResearchAgent:
    def __init__(self) -> None:
        pass

    async def get_specification(
        self,
        session: AsyncSession,
        product_key: str,
        category_key: str | None = None,
    ) -> ProductTemplate | None:
        stmt = select(ProductSpecification).where(ProductSpecification.product_key == product_key)
        res = await session.execute(stmt)
        row = res.scalar_one_or_none()
        if row:
            if list(row.required_fields or []) == ["quantity"]:
                # If it's a placeholder fallback template, try to run research again to heal/populate it
                healed = await self._research_new_product_spec(
                    session,
                    product_key,
                    category_key=row.category_key,
                )
                if healed and list(healed.required_fields) != ["quantity"]:
                    return healed
            return self._template_from_row(row)

        # Cache miss: Research new product specification
        return await self._research_new_product_spec(
            session,
            product_key,
            category_key=category_key,
        )

    async def get_all_specifications(self, session: AsyncSession) -> list[ProductTemplate]:
        stmt = select(ProductSpecification)
        res = await session.execute(stmt)
        rows = res.scalars().all()
        return [self._template_from_row(row) for row in rows]

    def _template_from_row(self, row: ProductSpecification) -> ProductTemplate:
        required_fields = list(row.required_fields or [])
        fields = [SpecField(**field) for field in (row.fields or [])]
        if required_fields == ["quantity"]:
            required_fields = ["specification", "quantity"]
            fields = [
                SpecField(
                    key="specification",
                    label="Product specification",
                    question=(
                        "Please share the size, material, grade, model, or other specification "
                        "needed to identify this product."
                    ),
                ),
                *fields,
            ]
        return ProductTemplate(
            category_key=row.category_key,
            product_key=row.product_key,
            label=row.product_name,
            aliases=row.aliases or [],
            required_fields=required_fields,
            optional_fields=row.optional_fields or [],
            fields=fields,
        )

    async def import_specifications_from_external_source(self, session: AsyncSession, source_data: dict) -> None:
        if "categories" in source_data:
            for cat_key, cat in source_data["categories"].items():
                for prod_key, prod in cat.get("products", {}).items():
                    await self._upsert_product_spec(session, cat_key, prod_key, prod)
        elif "product_key" in source_data:
            cat_key = source_data.get("category_key", "imported")
            prod_key = source_data["product_key"]
            await self._upsert_product_spec(session, cat_key, prod_key, source_data)
        elif isinstance(source_data, list):
            for item in source_data:
                if "product_key" in item:
                    cat_key = item.get("category_key", "imported")
                    prod_key = item["product_key"]
                    await self._upsert_product_spec(session, cat_key, prod_key, item)

    async def adjust_specification_for_inquiry(
        self, session: AsyncSession, product_key: str, user_provided_keys: list[str]
    ) -> None:
        stmt = select(ProductSpecification).where(ProductSpecification.product_key == product_key)
        res = await session.execute(stmt)
        row = res.scalar_one_or_none()
        if not row:
            return

        new_keys = [
            k
            for k in user_provided_keys
            if k not in (row.required_fields or [])
            and k not in (row.optional_fields or [])
            and k not in {"location", "urgency", "quantity"}
        ]

        if not new_keys:
            return

        # Add new keys to required_fields
        current_req = list(row.required_fields or [])
        current_fields = list(row.fields or [])

        for key in new_keys:
            current_req.append(key)
            label = key.replace("_", " ").title()
            current_fields.append({
                "key": key,
                "label": label,
                "question": f"What {label.lower()} do you need?",
                "options": []
            })

        row.required_fields = current_req
        row.fields = current_fields

        flag_modified(row, "required_fields")
        flag_modified(row, "fields")

        await session.flush()

    async def _upsert_product_spec(self, session: AsyncSession, cat_key: str, prod_key: str, prod: dict) -> None:
        stmt = select(ProductSpecification).where(ProductSpecification.product_key == prod_key)
        res = await session.execute(stmt)
        row = res.scalar_one_or_none()

        fields = prod.get("fields", [])
        fields_serialized = []
        for f in fields:
            if hasattr(f, "model_dump"):
                fields_serialized.append(f.model_dump())
            elif isinstance(f, dict):
                fields_serialized.append(f)
            else:
                fields_serialized.append(dict(f))

        name = prod.get("label") or prod.get("product_name") or prod_key.title()
        aliases = prod.get("aliases", [])
        required = list(dict.fromkeys(list(prod.get("required_fields", [])) + list(prod.get("optional_fields", []))))
        optional = []

        if row:
            row.category_key = cat_key
            row.product_name = name
            row.aliases = aliases
            row.required_fields = required
            row.optional_fields = optional
            row.fields = fields_serialized
            flag_modified(row, "aliases")
            flag_modified(row, "required_fields")
            flag_modified(row, "optional_fields")
            flag_modified(row, "fields")
        else:
            row = ProductSpecification(
                category_key=cat_key,
                product_key=prod_key,
                product_name=name,
                aliases=aliases,
                required_fields=required,
                optional_fields=optional,
                fields=fields_serialized
            )
            session.add(row)
        await session.flush()

    async def _research_new_product_spec(
        self,
        session: AsyncSession,
        product_key: str,
        category_key: str | None = None,
    ) -> ProductTemplate:
        # If live AI agent is enabled, use Vertex/Gemini via google-adk to research product specifications
        if is_live_agent_enabled():
            try:
                Agent = load_google_adk_agent_class()
                agent = Agent(
                    name="hardware_spec_research_agent",
                    model=settings.gemini_model,
                    instruction=(
                        f"You are an industrial hardware and tools research agent. "
                        f"Research the specification details for the product: '{product_key}' "
                        f"in category '{category_key or 'industrial_hardware'}'. "
                        f"Identify what attributes/specifications are required to buy or sell this item "
                        f"in an industrial sourcing context. Provide a clear question and a list of common options "
                        f"for each specification field."
                    ),
                    output_schema=ResearchSpecificationOutput,
                )
                research_result = await run_adk_agent(agent, f"Research specification schema for: {product_key}")
                if research_result:
                    # Construct ProductTemplate
                    combined_required = list(dict.fromkeys(list(research_result.required_fields or []) + list(research_result.optional_fields or [])))
                    template = ProductTemplate(
                    category_key=category_key or "tools",
                        product_key=product_key,
                        label=research_result.product_name,
                        aliases=research_result.aliases,
                        required_fields=combined_required,
                        optional_fields=[],
                        fields=research_result.fields,
                    )
                    # Cache/Upsert in database
                    stmt = select(ProductSpecification).where(ProductSpecification.product_key == product_key)
                    res = await session.execute(stmt)
                    existing_row = res.scalar_one_or_none()
                    if existing_row:
                        existing_row.category_key = template.category_key
                        existing_row.product_name = template.label
                        existing_row.aliases = template.aliases
                        existing_row.required_fields = template.required_fields
                        existing_row.optional_fields = template.optional_fields
                        existing_row.fields = [f.model_dump() for f in template.fields]
                        flag_modified(existing_row, "aliases")
                        flag_modified(existing_row, "required_fields")
                        flag_modified(existing_row, "optional_fields")
                        flag_modified(existing_row, "fields")
                    else:
                        row = ProductSpecification(
                            category_key=template.category_key,
                            product_key=template.product_key,
                            product_name=template.label,
                            aliases=template.aliases,
                            required_fields=template.required_fields,
                            optional_fields=template.optional_fields,
                            fields=[f.model_dump() for f in template.fields]
                        )
                        session.add(row)
                    await session.flush()
                    logger.info(
                        "product_spec_research_succeeded",
                        product_key=product_key,
                        category_key=template.category_key,
                        required_field_count=len(template.required_fields),
                    )
                    return template
                logger.warning(
                    "product_spec_research_empty",
                    product_key=product_key,
                    category_key=category_key,
                )
            except Exception as exc:
                logger.warning(
                    "product_spec_research_failed",
                    product_key=product_key,
                    category_key=category_key,
                    error_type=type(exc).__name__,
                )

        # Fallback heuristic spec templates
        if product_key == "hydraulic_jacks":
            template = ProductTemplate(
                category_key="tools",
                product_key="hydraulic_jacks",
                label="Hydraulic Jacks",
                aliases=["hydraulic jack", "jacks"],
                required_fields=["capacity", "quantity", "brand"],
                optional_fields=[],
                fields=[
                    SpecField(key="capacity", label="Capacity", question="What capacity (e.g. 10 ton) do you need?"),
                    SpecField(key="quantity", label="Quantity", question="How many pieces do you need?", options=[]),
                    SpecField(key="brand", label="Brand", question="Any preferred brand?", options=[])
                ]
            )
        elif category_key == "fasteners":
            label = product_key.replace("_", " ").title()
            template = ProductTemplate(
                category_key="fasteners",
                product_key=product_key,
                label=label,
                aliases=[product_key.lower().replace("_", " ")],
                required_fields=["type_or_standard", "size", "material", "quantity"],
                optional_fields=[],
                fields=[
                    SpecField(
                        key="type_or_standard",
                        label="Type or standard",
                        question="What fastener type or standard do you need?",
                    ),
                    SpecField(
                        key="size",
                        label="Size",
                        question="What diameter and length or size do you need?",
                    ),
                    SpecField(
                        key="material",
                        label="Material",
                        question="What material or grade do you need?",
                    ),
                    SpecField(
                        key="quantity",
                        label="Quantity",
                        question="How many pieces do you need?",
                    ),
                ],
            )
        else:
            label = product_key.replace("_", " ").title()
            template = ProductTemplate(
                category_key=category_key or "imported",
                product_key=product_key,
                label=label,
                aliases=[product_key.lower().replace("_", " ")],
                required_fields=["specification", "quantity"],
                optional_fields=[],
                fields=[
                    SpecField(
                        key="specification",
                        label="Product specification",
                        question=(
                            "Please share the size, material, grade, model, or other specification "
                            "needed to identify this product."
                        ),
                        options=[],
                    ),
                    SpecField(key="quantity", label="Quantity", question="How many pieces do you need?", options=[]),
                ]
            )

        # Cache/Upsert in database
        stmt = select(ProductSpecification).where(ProductSpecification.product_key == template.product_key)
        res = await session.execute(stmt)
        existing_row = res.scalar_one_or_none()
        if existing_row:
            existing_row.category_key = template.category_key
            existing_row.product_name = template.label
            existing_row.aliases = template.aliases
            existing_row.required_fields = template.required_fields
            existing_row.optional_fields = template.optional_fields
            existing_row.fields = [f.model_dump() for f in template.fields]
            flag_modified(existing_row, "aliases")
            flag_modified(existing_row, "required_fields")
            flag_modified(existing_row, "optional_fields")
            flag_modified(existing_row, "fields")
        else:
            row = ProductSpecification(
                category_key=template.category_key,
                product_key=template.product_key,
                product_name=template.label,
                aliases=template.aliases,
                required_fields=template.required_fields,
                optional_fields=template.optional_fields,
                fields=[f.model_dump() for f in template.fields]
            )
            session.add(row)
        await session.flush()
        return template
