from pydantic import ValidationError

from app.agentic.actions import AgentAction, InquiryState
from app.agentic.tools.contracts import (
    AskMissingSpecInput,
    CreateSupplierProfileInput,
    FindRelevantSuppliersInput,
    TOOL_INPUT_MODELS,
)
from app.agentic.tools.registry import TOOL_SPECS, ToolRegistry


def test_every_agent_action_has_tool_contract() -> None:
    assert set(TOOL_INPUT_MODELS) == set(AgentAction)
    assert set(TOOL_SPECS) == set(AgentAction)


def test_find_relevant_suppliers_limit_is_capped() -> None:
    try:
        FindRelevantSuppliersInput.model_validate({"inquiry_id": "inq-1", "limit": 99})
    except ValidationError as exc:
        assert "less than or equal to 8" in str(exc)
    else:
        raise AssertionError("Expected validation error for supplier limit")


def test_supplier_profile_contract_normalizes_all_scope() -> None:
    payload = CreateSupplierProfileInput.model_validate(
        {
            "user_id": "user-1",
            "shop_name": "Universal Supply",
            "categories": ["ALL"],
            "products": ["*"],
            "materials": ["Any"],
        }
    )

    assert payload.categories == ["all"]
    assert payload.products == ["all"]
    assert payload.materials == ["all"]


def test_missing_spec_contract_allows_only_small_question_batches() -> None:
    try:
        AskMissingSpecInput.model_validate(
            {
                "inquiry_id": "inq-1",
                "missing_fields": ["diameter", "length", "material", "grade", "finish", "quantity"],
            }
        )
    except ValidationError as exc:
        assert "at most 5" in str(exc)
    else:
        raise AssertionError("Expected validation error for too many missing fields")


def test_registry_validates_good_payload_without_execution() -> None:
    observation = ToolRegistry().dry_run(
        InquiryState.registered,
        AgentAction.create_inquiry,
        {"buyer_id": "buyer-1", "raw_message": "Need M8 SS bolts 500 pcs"},
    )

    assert observation.status == "blocked"
    assert observation.state == InquiryState.draft_inquiry
    assert observation.output_json["tool_status"] == "not_implemented"
    assert observation.output_json["validated_input"]["buyer_id"] == "buyer-1"


def test_registry_rejects_invalid_payload() -> None:
    observation = ToolRegistry().dry_run(
        InquiryState.registered,
        AgentAction.create_inquiry,
        {"buyer_id": "buyer-1", "raw_message": ""},
    )

    assert observation.status == "failed"
    assert observation.state == InquiryState.registered


def test_registry_blocks_action_before_payload_validation() -> None:
    observation = ToolRegistry().dry_run(
        InquiryState.missing_specs,
        AgentAction.route_inquiry_to_suppliers,
        {},
    )

    assert observation.status == "blocked"
    assert observation.state == InquiryState.missing_specs
    assert "not allowed" in observation.error
