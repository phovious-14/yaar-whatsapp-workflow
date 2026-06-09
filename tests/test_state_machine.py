from app.agentic.actions import AgentAction, InquiryState
from app.agentic.schemas import StateTransitionRequest
from app.agentic.state_machine import YaarStateMachine


def test_registered_can_start_draft_inquiry() -> None:
    result = YaarStateMachine().validate(
        StateTransitionRequest(
            current_state=InquiryState.registered,
            action=AgentAction.create_inquiry,
        )
    )

    assert result.allowed is True
    assert result.next_state == InquiryState.draft_inquiry


def test_missing_specs_cannot_route_to_suppliers() -> None:
    result = YaarStateMachine().validate(
        StateTransitionRequest(
            current_state=InquiryState.missing_specs,
            action=AgentAction.route_inquiry_to_suppliers,
            target_state=InquiryState.routed_to_suppliers,
        )
    )

    assert result.allowed is False
    assert result.next_state == InquiryState.missing_specs
    assert "not allowed" in result.reason


def test_missing_specs_can_be_marked_ready_after_required_fields() -> None:
    result = YaarStateMachine().validate(
        StateTransitionRequest(
            current_state=InquiryState.missing_specs,
            action=AgentAction.mark_ready_to_route,
            target_state=InquiryState.ready_to_route,
        )
    )

    assert result.allowed is True
    assert result.next_state == InquiryState.ready_to_route
    assert "route_inquiry_to_suppliers" in result.allowed_actions


def test_ready_to_route_can_route_to_waiting_for_quotes() -> None:
    result = YaarStateMachine().validate(
        StateTransitionRequest(
            current_state=InquiryState.ready_to_route,
            action=AgentAction.route_inquiry_to_suppliers,
            target_state=InquiryState.waiting_for_quotes,
        )
    )

    assert result.allowed is True
    assert result.next_state == InquiryState.waiting_for_quotes


def test_invalid_target_state_is_blocked_even_when_action_is_allowed() -> None:
    result = YaarStateMachine().validate(
        StateTransitionRequest(
            current_state=InquiryState.ready_to_route,
            action=AgentAction.route_inquiry_to_suppliers,
            target_state=InquiryState.quotes_ready,
        )
    )

    assert result.allowed is False
    assert "can only move to" in result.reason


def test_same_state_side_effect_is_allowed() -> None:
    result = YaarStateMachine().validate(
        StateTransitionRequest(
            current_state=InquiryState.waiting_for_quotes,
            action=AgentAction.save_quote,
        )
    )

    assert result.allowed is True
    assert result.next_state == InquiryState.waiting_for_quotes


def test_terminal_state_blocks_mutating_actions() -> None:
    result = YaarStateMachine().validate(
        StateTransitionRequest(
            current_state=InquiryState.cancelled,
            action=AgentAction.create_inquiry,
        )
    )

    assert result.allowed is False
    assert result.next_state == InquiryState.cancelled
    assert "terminal" in result.reason


def test_supplier_selected_closes_after_log_action() -> None:
    result = YaarStateMachine().validate(
        StateTransitionRequest(
            current_state=InquiryState.supplier_selected,
            action=AgentAction.log_agent_action,
        )
    )

    assert result.allowed is True
    assert result.next_state == InquiryState.closed
