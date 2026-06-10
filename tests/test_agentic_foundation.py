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
    assert result.observations[0].output_json["inquiry_intake"]["extraction"]["product_key"] == "bolts"
    assert result.observations[0].output_json["inquiry_intake"]["missing_spec_plan"]["next_field"] == "length"
    assert "supplier_matches" not in result.observations[0].output_json


def test_runtime_marks_supplier_matching_as_db_required_for_ready_inquiry(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(phone_e164="919999999999", current_state=InquiryState.registered)

    result = asyncio.run(runtime.run(context, "Need M8 x 40 SS304 bolts 500 pcs near Odhav"))

    assert result.handled is True
    supplier_matching = result.observations[0].output_json["supplier_matching"]
    assert supplier_matching["status"] == "db_required"
    assert "verified supplier rows" in supplier_matching["reason"]


def test_runtime_includes_supplier_quote_parse_for_supplier_reply(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(
        phone_e164="919824001111",
        current_state=InquiryState.waiting_for_quotes,
        active_inquiry_id="inq-1",
        role="supplier",
        metadata={"supplier_id": "sup-1"},
    )

    result = asyncio.run(runtime.run(context, "Rs 10 per pc ready stock ETA today MOQ 100"))

    assert result.handled is True
    parsed = result.observations[0].output_json["supplier_quote_parse"]
    assert parsed["response_type"] == "quote"
    assert parsed["price"] == 10
    assert parsed["missing_fields"] == []


def test_runtime_includes_buyer_quote_summary_when_quote_history_exists(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(
        phone_e164="919824001111",
        current_state=InquiryState.waiting_for_quotes,
        active_inquiry_id="YQ-1",
        role="supplier",
        metadata={
            "supplier_id": "sup-latest",
            "product_label": "bolts",
            "parsed_quotes": [
                {
                    "quote_id": "q1",
                    "supplier_id": "sup-1",
                    "response_type": "quote",
                    "price": 11,
                    "currency": "INR",
                    "unit": "piece",
                    "availability": "in_stock",
                    "eta_text": "2 hours",
                    "eta_hours": 2,
                    "minimum_order_qty": 50,
                    "confidence": 0.9,
                }
            ],
        },
    )

    result = asyncio.run(runtime.run(context, "Rs 10 per pc ready stock ETA today MOQ 100"))

    summary = result.observations[0].output_json["buyer_quote_summary"]
    assert summary["product_label"] == "bolts"
    assert summary["cheapest_option_number"] == 1
    assert summary["fastest_option_number"] == 1
    assert "Available supplier options" in summary["summary_text"]


def test_runtime_includes_recovery_observation_when_metadata_present(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(
        phone_e164="system",
        current_state=InquiryState.waiting_for_quotes,
        metadata={
            "recovery": {
                "now": "2026-06-09T12:00:00Z",
                "inquiries": [
                    {
                        "inquiry_id": "inq-1",
                        "state": "waiting_for_quotes",
                        "expires_at": "2026-06-09T11:59:00Z",
                    }
                ],
            }
        },
    )

    result = asyncio.run(runtime.run(context, None))

    recovery = result.observations[0].output_json["recovery"]
    assert recovery["checked_counts"]["inquiries"] == 1
    assert recovery["decisions"][0]["decision_type"] == "expire_inquiry"
