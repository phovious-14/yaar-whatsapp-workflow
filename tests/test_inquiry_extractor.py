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
        optional_fields=["head_type", "drive_type", "finish", "thread_type", "standard", "application", "packing_qty", "brand"],
        fields=[
            SpecField(key="subcategory", label="Screw Type", question="What type of screw do you need?", options=["Wood Screw", "Machine Screw", "Self Tapping Screw", "Self Drilling Screw", "Drywall Screw", "Chipboard Screw", "Concrete Screw", "Roofing Screw", "Lag Screw", "Security Screw", "Sheet Metal Screw", "Set Screw"]),
            SpecField(key="diameter", label="Diameter / Size", question="What screw diameter or size do you need?", options=["M1", "M1.2", "M1.6", "M2", "M2.5", "M3", "M4", "M5", "M6", "M8", "M10", "M12", "6", "8", "10", "12", "14"]),
            SpecField(key="length", label="Length", question="What screw length do you need?", options=["4mm", "6mm", "8mm", "10mm", "12mm", "16mm", "20mm", "25mm", "30mm", "40mm", "50mm", "60mm", "75mm", "100mm", "150mm", "200mm"]),
            SpecField(key="material", label="Material", question="Which screw material do you need?", options=["Mild Steel", "Carbon Steel", "SS201", "SS304", "SS316", "Brass", "Copper", "Aluminum", "Titanium", "Nylon"]),
            SpecField(key="head_type", label="Head Type", question="Which head type should suppliers quote?", options=["Flat Head", "Pan Head", "Round Head", "Hex Head", "Button Head", "Truss Head", "Oval Head", "Socket Cap Head", "Countersunk", "Bugle Head", "Wafer Head", "Flange Head"]),
            SpecField(key="drive_type", label="Drive Type", question="Which drive type do you need?", options=["Phillips", "Slotted", "Pozidriv", "Torx", "Allen", "Square", "Tri-Wing", "Security Torx"]),
            SpecField(key="finish", label="Finish / Coating", question="What finish or coating do you need?", options=["Zinc Plated", "Hot Dip Galvanized", "Black Oxide", "Nickel Plated", "Chrome Plated", "Phosphate Coated", "Ruspert Coated", "Plain Finish"]),
            SpecField(key="thread_type", label="Thread Type", question="Which thread type do you need?", options=["Fully Threaded", "Partially Threaded", "Fine Thread", "Coarse Thread", "Twin Thread", "High-Low Thread"]),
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
    assert plan.extraction.structured_json["subcategory"] == "Machine Screw"
    assert plan.extraction.structured_json["diameter"] == "M6"
    assert plan.extraction.structured_json["length"] == "25mm"
    assert plan.extraction.structured_json["material"] == "SS304"
    assert plan.extraction.structured_json["quantity"] == 500
    assert plan.extraction.structured_json["location"] == "Odhav"


def test_extractor_asks_one_screw_spec_at_a_time() -> None:
    agent = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([get_test_screws_template()]))

    plan = asyncio.run(agent.build_intake_plan(InquiryExtractionInput(raw_message="Need screws")))

    assert plan.ready_to_route is False
    assert plan.missing_spec_plan is not None
    assert plan.missing_spec_plan.missing_fields == ["subcategory", "diameter", "length", "material", "quantity"]
    assert plan.missing_spec_plan.next_field == "subcategory"
    assert plan.missing_spec_plan.next_label == "Screw Type"
    assert plan.next_prompt is not None
    assert plan.next_prompt.body == "I can route this faster if I know one more detail.\n\nWhat type of screw do you need?"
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
