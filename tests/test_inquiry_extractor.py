from app.agentic.inquiry_extractor import InquiryExtractionInput, InquiryExtractorAgent
from app.agentic.spec_templates import ProductTemplate, SpecField, ProductSpecCatalog
import asyncio


def get_test_screws_template() -> ProductTemplate:
    return ProductTemplate(
        category_key="fasteners",
        product_key="screws",
        label="Screws",
        aliases=["screw", "screws", "fastener screw"],
        required_fields=["subcategory", "diameter", "length", "material", "quantity"],
        optional_fields=[],
        fields=[
            SpecField(key="subcategory", label="Screw Type", question="What type of screw do you need?", options=["Wood Screw", "Machine Screw", "Self Tapping Screw", "Self Drilling Screw", "Drywall Screw", "Chipboard Screw", "Concrete Screw", "Roofing Screw", "Lag Screw", "Security Screw", "Sheet Metal Screw", "Set Screw"]),
            SpecField(key="diameter", label="Diameter / Size", question="What screw diameter or size do you need?", options=["M1", "M1.2", "M1.6", "M2", "M2.5", "M3", "M4", "M5", "M6", "M8", "M10", "M12", "6", "8", "10", "12", "14"]),
            SpecField(key="length", label="Length", question="What screw length do you need?", options=["4mm", "6mm", "8mm", "10mm", "12mm", "16mm", "20mm", "25mm", "30mm", "40mm", "50mm", "60mm", "75mm", "100mm", "150mm", "200mm"]),
            SpecField(key="material", label="Material", question="Which screw material do you need?", options=["Mild Steel", "Carbon Steel", "SS201", "SS304", "SS316", "Brass", "Copper", "Aluminum", "Titanium", "Nylon"]),
            SpecField(key="quantity", label="Quantity", question="How many pieces do you need?", options=[])
        ]
    )


def test_catalog_identifies_screw_template_from_sheet_terms() -> None:
    catalog = ProductSpecCatalog.from_templates([get_test_screws_template()])

    template = catalog.identify("Need M6 x 25 SS304 allen machine screws 500 pcs")

    assert template is not None
    assert template.product_key == "screws"
    assert template.category_key == "fasteners"


def test_extractor_parses_complete_screw_example() -> None:
    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([get_test_screws_template()]))

    plan = asyncio.run(agent.build_intake_plan(
        InquiryExtractionInput(raw_message="Need M6 x 25 SS304 allen machine screws 500 pcs near Odhav urgent")
    ))

    assert plan.ready_to_route is True
    assert plan.next_prompt is None
    assert plan.extraction.product_key == "screws"
    assert plan.extraction.catalog_product_id == "machine-screws"
    assert plan.extraction.structured_json["subcategory"] == "Machine Screw"
    assert plan.extraction.structured_json["diameter"] == "M6"
    assert plan.extraction.structured_json["length"] == "25mm"
    assert plan.extraction.structured_json["material"] == "SS304"
    assert plan.extraction.structured_json["quantity"] == 500
    assert plan.extraction.structured_json["location"] == "Odhav"


def test_extractor_preserves_exact_fastener_catalog_product() -> None:
    template = ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        aliases=["bolt", "bolts", "hex bolt"],
        required_fields=["diameter"],
        optional_fields=[],
        fields=[SpecField(key="diameter", label="Diameter", question="What diameter?", options=["M6", "M8"])],
    )
    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([template]))

    plan = asyncio.run(
        agent.build_intake_plan(InquiryExtractionInput(raw_message="I need hex bolt M8"))
    )

    assert plan.extraction.product_key == "bolts"
    assert plan.extraction.catalog_product_id == "hex-bolts"


def test_extractor_asks_one_screw_spec_at_a_time() -> None:
    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([get_test_screws_template()]))

    plan = asyncio.run(agent.build_intake_plan(InquiryExtractionInput(raw_message="Need screws")))

    assert plan.ready_to_route is False
    assert plan.missing_spec_plan is not None
    assert plan.missing_spec_plan.missing_fields == ["subcategory", "diameter", "length", "material", "quantity"]
    assert plan.missing_spec_plan.next_field == "subcategory"
    assert plan.missing_spec_plan.next_label == "Screw Type"
    assert plan.next_prompt is not None
    assert plan.next_prompt.body == "What type of screw do you need?"
    assert plan.next_prompt.button_text == "Screw Type"


def test_extractor_keeps_inquiry_missing_until_required_length_is_known() -> None:
    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([get_test_screws_template()]))

    plan = asyncio.run(agent.build_intake_plan(InquiryExtractionInput(raw_message="Need M6 SS304 Machine Screw 500 pcs near Odhav")))

    assert plan.ready_to_route is False
    assert plan.missing_spec_plan is not None
    assert plan.missing_spec_plan.next_field == "length"
    assert plan.next_prompt is not None
    assert plan.next_prompt.button_text == "Length"


def test_extractor_marks_unknown_product_for_review() -> None:
    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([get_test_screws_template()]))

    plan = asyncio.run(agent.build_intake_plan(InquiryExtractionInput(raw_message="Need something for a custom machine")))

    assert plan.ready_to_route is False
    assert plan.missing_spec_plan is None
    assert plan.extraction.needs_human_review is True
    assert plan.extraction.confidence < 0.5


def test_plan_missing_specs_generates_fallback_field() -> None:
    from app.agentic.spec_templates import ProductTemplate
    template = ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        required_fields=["brand"],
        fields=[]
    )
    catalog = ProductSpecCatalog.from_templates([template])
    plan = catalog.plan_missing_specs(template, {})
    
    assert plan.ready is False
    assert plan.next_field == "brand"
    assert plan.next_label == "Brand"
    assert plan.question == "What brand do you need?"
    assert plan.options == []


def test_extractor_extracts_unknown_product_name_and_key() -> None:
    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([]))
    
    extraction = asyncio.run(agent.extract(InquiryExtractionInput(raw_message="Need abrasives 500 pcs near Odhav")))
    
    assert extraction.product_name == "Abrasives"
    assert extraction.product_key == "abrasives"
    assert extraction.structured_json["quantity"] == 500
    assert extraction.structured_json["location"] == "Odhav"


def test_unknown_product_does_not_create_runtime_schema() -> None:
    from unittest.mock import AsyncMock, MagicMock, patch
    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([]))
    
    session = AsyncMock()
    # Mock no templates in DB
    session.execute.return_value = MagicMock(scalar_one_or_none=lambda: None, scalars=lambda: MagicMock(all=lambda: []))
    
    with patch("app.agentic.research_agent.is_live_agent_enabled", return_value=False):
        plan = asyncio.run(agent.build_intake_plan(
            InquiryExtractionInput(raw_message="Need abrasives near Odhav"),
            session=session
        ))
        
        assert plan.ready_to_route is False
        assert plan.specification is None
        assert plan.missing_spec_plan is None


def test_unpublished_fastener_does_not_trigger_runtime_research() -> None:
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.agentic.spec_templates import ProductTemplate, SpecField

    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([]))
    session = AsyncMock()
    session.execute.return_value = MagicMock(
        scalar_one_or_none=lambda: None,
        scalars=lambda: MagicMock(all=lambda: []),
    )
    researched = ProductTemplate(
        category_key="fasteners",
        product_key="rivets",
        label="Rivets",
        required_fields=["diameter", "length", "material", "quantity"],
        fields=[
            SpecField(key="diameter", label="Diameter", question="What diameter?"),
            SpecField(key="length", label="Length", question="What length?"),
            SpecField(key="material", label="Material", question="What material?"),
            SpecField(key="quantity", label="Quantity", question="How many pieces?"),
        ],
    )

    with patch(
        "app.agentic.research_agent.HardwareResearchAgent.get_specification",
        new_callable=AsyncMock,
        return_value=researched,
    ) as research:
        plan = asyncio.run(
            agent.build_intake_plan(
                InquiryExtractionInput(raw_message="Need 500 blind rivets"),
                session=session,
            )
        )

    research.assert_not_awaited()
    assert plan.extraction.product_category == "fasteners"
    assert plan.extraction.product_key == "rivets"
    assert plan.extraction.structured_json["quantity"] == 500
    assert plan.specification is None
    assert plan.missing_spec_plan is None


def test_live_extraction_normalizes_known_fastener_category() -> None:
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.agentic.inquiry_extractor import InquiryExtractionOutput

    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([]))
    llm_output = InquiryExtractionOutput(
        product_category="tools",
        product_key="blind_rivet",
        product_name="Blind Rivet",
        structured_json={"quantity": 500},
        confidence=0.9,
        needs_human_review=False,
        reason="LLM classification",
    )

    with patch(
        "app.agentic.inquiry_extractor.is_live_agent_enabled",
        return_value=True,
    ), patch(
        "app.agentic.inquiry_extractor.load_google_adk_agent_class",
        return_value=MagicMock(),
    ), patch(
        "app.agentic.inquiry_extractor.run_adk_agent",
        new_callable=AsyncMock,
        return_value=llm_output,
    ):
        extraction = asyncio.run(
            agent.extract(
                InquiryExtractionInput(raw_message="Need 500 blind rivets")
            )
        )

    assert extraction.product_category == "fasteners"
    assert extraction.product_key == "rivets"
    assert extraction.product_name == "Rivets"


def test_live_extraction_discards_invented_nut_bolt_set_specs() -> None:
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.agentic.inquiry_extractor import InquiryExtractionOutput

    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([]))
    fabricated = InquiryExtractionOutput(
        product_category="fasteners",
        product_key="bolts",
        product_name="Bolts",
        structured_json={
            "diameter": "M8",
            "quantity": 80,
            "grade": "A4-80",
            "finish": "Zinc Plated",
            "length": "20mm",
            "material": "Brass",
        },
        confidence=0.99,
        needs_human_review=False,
        reason="Complete request",
    )

    with patch(
        "app.agentic.inquiry_extractor.is_live_agent_enabled",
        return_value=True,
    ), patch(
        "app.agentic.inquiry_extractor.run_adk_agent",
        new_callable=AsyncMock,
        return_value=fabricated,
    ) as live_agent:
        extraction = asyncio.run(
            agent.extract(
                InquiryExtractionInput(raw_message="Need nut bolt set M8, 100 sets.")
            )
        )

    live_agent.assert_not_awaited()
    assert extraction.product_name == "Nut and bolt set"
    assert extraction.product_key is None
    assert extraction.structured_json == {"diameter": "M8", "quantity": 100}
    assert extraction.needs_human_review is True


def test_live_allen_bolt_uses_exact_product_and_discards_guessed_specs() -> None:
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.agentic.inquiry_extractor import InquiryExtractionOutput

    screws = ProductTemplate(
        category_key="fasteners",
        product_key="screws",
        label="Screws",
        aliases=["screw", "screws"],
        required_fields=["head_type", "drive_type", "diameter", "length", "material", "quantity"],
        fields=[
            SpecField(key="head_type", label="Head type", question="Head?", options=["Socket Head", "Hex Head"]),
            SpecField(key="drive_type", label="Drive type", question="Drive?", options=["Hex Socket", "Phillips"]),
            SpecField(key="diameter", label="Diameter", question="Diameter?", options=["M6", "M8"]),
            SpecField(key="length", label="Length", question="Length?", options=["20mm", "25mm"]),
            SpecField(key="material", label="Material", question="Material?", options=["MS", "Brass"]),
            SpecField(key="quantity", label="Quantity", question="Quantity?", input_type="number"),
        ],
    )
    bolts = ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        aliases=["bolt", "bolts"],
        required_fields=["diameter", "quantity"],
        fields=[
            SpecField(key="diameter", label="Diameter", question="Diameter?", options=["M8"]),
            SpecField(key="quantity", label="Quantity", question="Quantity?", input_type="number"),
        ],
    )
    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([bolts, screws]))
    fabricated = InquiryExtractionOutput(
        product_category="fasteners",
        product_key="bolts",
        product_name="Bolts",
        structured_json={
            "diameter": "M8",
            "length": "20mm",
            "material": "MS",
            "quantity": 100,
            "head_type": "Hex Head",
        },
        confidence=0.99,
        needs_human_review=False,
        reason="Complete request",
    )

    with patch(
        "app.agentic.inquiry_extractor.is_live_agent_enabled",
        return_value=True,
    ), patch(
        "app.agentic.inquiry_extractor.load_google_adk_agent_class",
        return_value=MagicMock(),
    ), patch(
        "app.agentic.inquiry_extractor.run_adk_agent",
        new_callable=AsyncMock,
        return_value=fabricated,
    ):
        plan = asyncio.run(
            agent.build_intake_plan(
                InquiryExtractionInput(raw_message="Need Allen bolt M8")
            )
        )

    assert plan.extraction.catalog_product_id == "socket-head-screws"
    assert plan.extraction.product_key == "screws"
    assert plan.extraction.product_name == "Socket head screws"
    assert plan.extraction.structured_json == {
        "head_type": "Socket Head",
        "drive_type": "Hex Socket",
        "diameter": "M8",
    }
    assert plan.ready_to_route is False
    assert plan.missing_spec_plan is not None
    assert plan.missing_spec_plan.missing_fields == ["length", "material", "quantity"]
