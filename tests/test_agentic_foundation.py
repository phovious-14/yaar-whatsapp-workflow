import asyncio

from app.agentic.actions import AgentAction, InquiryState, allowed_action_names, is_action_allowed
from app.agentic.runtime import AgenticWorkflowRuntime
from app.agentic.schemas import AgentContext
from app.core.config import settings


def test_missing_specs_blocks_supplier_routing() -> None:
    assert is_action_allowed(InquiryState.missing_specs, AgentAction.ask_missing_spec)
    assert not is_action_allowed(InquiryState.missing_specs, AgentAction.route_inquiry_to_suppliers)


def test_ready_to_route_allows_supplier_fanout() -> None:
    assert is_action_allowed(InquiryState.ready_to_route, AgentAction.find_relevant_suppliers)
    assert is_action_allowed(InquiryState.ready_to_route, AgentAction.route_inquiry_to_suppliers)


def test_allowed_action_names_are_prompt_safe_strings() -> None:
    names = allowed_action_names(InquiryState.waiting_for_quotes)

    assert "parse_supplier_quote" in names
    assert "route_inquiry_to_suppliers" not in names


def test_runtime_is_inactive_when_feature_flag_off() -> None:
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(phone_e164="919999999999", current_state=InquiryState.registered)

    result = asyncio.run(runtime.run(context, "Need bolts"))

    assert result.handled is False
    assert result.observations == []


def test_runtime_uses_state_machine_when_feature_flag_on(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(phone_e164="919999999999", current_state=InquiryState.closed)

    result = asyncio.run(runtime.run(context, "Need bolts"))

    assert result.handled is True
    assert result.observations[0].status == "blocked"
    assert "terminal" in result.observations[0].error


def test_runtime_includes_router_observation_when_enabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(phone_e164="919999999999", current_state=InquiryState.registered)

    result = asyncio.run(runtime.run(context, "Need M8 bolts 500 pcs"))

    assert result.handled is True
    assert result.observations[0].output_json["router"]["intent"] == "new_inquiry"
