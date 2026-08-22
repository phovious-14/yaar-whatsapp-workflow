from app.agentic.spec_templates import ProductSpecCatalog, ProductTemplate, SpecField, build_spec_prompt
from app.services.workflow_orchestrator import WorkflowOrchestrator


def _screw_template() -> ProductTemplate:
    return ProductTemplate(
        category_key="fasteners",
        product_key="screws",
        label="Screws",
        required_fields=["diameter", "material", "quantity"],
        fields=[
            SpecField(
                key="diameter",
                label="Diameter / Size",
                question="What screw diameter or size do you need?",
                options=["M4", "M5", "M6"],
            ),
            SpecField(
                key="material",
                label="Material",
                question="Which screw material do you need?",
                options=["Custom corrosion-resistant alloy", "SS304", "SS316"],
            ),
            SpecField(key="quantity", label="Quantity", question="How many pieces do you need?"),
        ],
    )


def test_mobile_prompt_matches_whatsapp_question_and_options() -> None:
    catalog = ProductSpecCatalog.from_templates([_screw_template()])
    plan = catalog.plan_missing_specs(_screw_template(), {"diameter": "M6"})
    prompt = build_spec_prompt(plan)
    whatsapp = WorkflowOrchestrator()._missing_spec_response_for_plan(plan)

    assert prompt is not None
    assert prompt["field"] == "material"
    assert whatsapp.response_interaction.body.startswith("🧩 *Step 2 of 3: Material*")
    assert whatsapp.response_interaction.body.endswith(prompt["question"])
    assert prompt["options"][0] == "Custom corrosion-resistant alloy"
    assert whatsapp.response_interaction.rows[0].title == "Custom corrosion-resista"
    assert whatsapp.response_interaction.rows[0].id == "spec_answer_1"
    assert prompt["input_type"] == "single_select"
    assert prompt["allow_custom"] is True
    assert prompt["progress"] == {"current": 2, "total": 3, "remaining": 2}


def test_open_ended_prompt_keeps_same_question_without_options() -> None:
    catalog = ProductSpecCatalog.from_templates([_screw_template()])
    plan = catalog.plan_missing_specs(
        _screw_template(),
        {"diameter": "M6", "material": "SS304"},
    )
    prompt = build_spec_prompt(plan)
    whatsapp = WorkflowOrchestrator()._missing_spec_response_for_plan(plan)

    assert prompt is not None
    assert whatsapp.response_text.startswith("🧩 *Step 3 of 3: Quantity*")
    assert whatsapp.response_text.endswith(prompt["question"])
    assert prompt["options"] == []
    assert prompt["input_type"] == "text"
    assert prompt["progress"] == {"current": 3, "total": 3, "remaining": 1}


def test_long_option_sets_are_paginated_without_losing_full_values() -> None:
    options = [f"Diameter option {index} with full label" for index in range(1, 19)]
    template = ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        required_fields=["diameter", "quantity"],
        fields=[
            SpecField(key="diameter", label="Diameter", question="Choose diameter", options=options, allow_custom=False),
            SpecField(key="quantity", label="Quantity", question="Quantity?"),
        ],
    )
    plan = ProductSpecCatalog.from_templates([template]).plan_missing_specs(template, {})
    prompt = build_spec_prompt(plan)
    service = WorkflowOrchestrator()

    first = service._missing_spec_response_for_plan(plan).response_interaction
    middle = service._missing_spec_response_from_plan(
        plan.question,
        plan.next_label,
        plan.options,
        current_step=1,
        total_steps=2,
        option_offset=8,
    ).response_interaction
    last = service._missing_spec_response_from_plan(
        plan.question,
        plan.next_label,
        plan.options,
        current_step=1,
        total_steps=2,
        option_offset=16,
    ).response_interaction

    assert prompt["options"] == options
    assert len(first.rows) == 9
    assert first.rows[-1].id == "spec_page_8"
    assert len(middle.rows) == 10
    assert {middle.rows[-2].id, middle.rows[-1].id} == {"spec_page_0", "spec_page_16"}
    assert [row.id for row in last.rows] == ["spec_answer_17", "spec_answer_18", "spec_page_8"]
