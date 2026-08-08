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
    whatsapp = WorkflowOrchestrator()._missing_spec_response_from_plan(
        plan.question,
        plan.next_label,
        plan.options,
    )

    assert prompt is not None
    assert prompt["field"] == "material"
    assert prompt["question"] == whatsapp.response_interaction.body
    assert prompt["options"] == [row.title for row in whatsapp.response_interaction.rows]
    assert prompt["options"][0] == "Custom corrosion-resista"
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
    whatsapp = WorkflowOrchestrator()._missing_spec_response_from_plan(
        plan.question,
        plan.next_label,
        plan.options,
    )

    assert prompt is not None
    assert prompt["question"] == whatsapp.response_text
    assert prompt["options"] == []
    assert prompt["input_type"] == "text"
    assert prompt["progress"] == {"current": 3, "total": 3, "remaining": 1}
