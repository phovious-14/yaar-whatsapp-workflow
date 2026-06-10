from app.agentic.inquiry_extractor import InquiryExtractionInput, InquiryExtractorAgent
from app.agentic.spec_templates import get_product_spec_catalog
import asyncio


def test_catalog_identifies_screw_template_from_sheet_terms() -> None:
    catalog = get_product_spec_catalog()

    template = catalog.identify("Need M6 x 25 SS304 allen machine screws 500 pcs")

    assert template is not None
    assert template.product_key == "screws"
    assert template.category_key == "fasteners"


def test_extractor_parses_complete_screw_example() -> None:
    agent = InquiryExtractorAgent()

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


def test_extractor_asks_one_bolt_spec_at_a_time() -> None:
    agent = InquiryExtractorAgent()

    plan = asyncio.run(agent.build_intake_plan(InquiryExtractionInput(raw_message="Need bolts")))

    assert plan.ready_to_route is False
    assert plan.missing_spec_plan is not None
    assert plan.missing_spec_plan.missing_fields == ["diameter", "length", "material", "quantity"]
    assert plan.missing_spec_plan.next_field == "diameter"
    assert plan.missing_spec_plan.next_label == "Diameter / Size"
    assert plan.next_prompt is not None
    assert plan.next_prompt.body == "I can route this faster if I know one more detail.\n\nWhat bolt diameter do you need?"
    assert plan.next_prompt.button_text == "Diameter / Size"


def test_extractor_keeps_inquiry_missing_until_required_length_is_known() -> None:
    agent = InquiryExtractorAgent()

    plan = asyncio.run(agent.build_intake_plan(InquiryExtractionInput(raw_message="Need M8 SS304 bolts 500 pcs near Odhav")))

    assert plan.ready_to_route is False
    assert plan.missing_spec_plan is not None
    assert plan.missing_spec_plan.next_field == "length"
    assert plan.next_prompt is not None
    assert plan.next_prompt.button_text == "Length"


def test_extractor_marks_unknown_product_for_review() -> None:
    agent = InquiryExtractorAgent()

    plan = asyncio.run(agent.build_intake_plan(InquiryExtractionInput(raw_message="Need something for a custom machine")))

    assert plan.ready_to_route is False
    assert plan.missing_spec_plan is None
    assert plan.extraction.needs_human_review is True
    assert plan.extraction.confidence < 0.5
