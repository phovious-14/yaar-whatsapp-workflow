from app.agentic.actions import AgentAction, InquiryState, allowed_action_names, is_action_allowed
from app.agentic.schemas import StateTransitionRequest, StateTransitionResult


TERMINAL_STATES = {
    InquiryState.closed,
    InquiryState.cancelled,
    InquiryState.expired,
}


# Action-driven state transitions. Actions not listed here can still be allowed side effects
# that keep the workflow in the same state, such as logging or waiting.
ACTION_TARGETS: dict[tuple[InquiryState, AgentAction], set[InquiryState]] = {
    (InquiryState.new_user, AgentAction.register_user): {InquiryState.registered},
    (InquiryState.new_user, AgentAction.set_user_role): {InquiryState.registered},
    (InquiryState.registered, AgentAction.create_inquiry): {InquiryState.draft_inquiry},
    (InquiryState.draft_inquiry, AgentAction.check_missing_specs): {
        InquiryState.missing_specs,
        InquiryState.ready_to_route,
    },
    (InquiryState.draft_inquiry, AgentAction.mark_ready_to_route): {InquiryState.ready_to_route},
    (InquiryState.draft_inquiry, AgentAction.cancel_inquiry): {InquiryState.cancelled},
    (InquiryState.draft_inquiry, AgentAction.request_human_review): {InquiryState.human_review},
    (InquiryState.missing_specs, AgentAction.check_missing_specs): {
        InquiryState.missing_specs,
        InquiryState.ready_to_route,
    },
    (InquiryState.missing_specs, AgentAction.mark_ready_to_route): {InquiryState.ready_to_route},
    (InquiryState.missing_specs, AgentAction.cancel_inquiry): {InquiryState.cancelled},
    (InquiryState.missing_specs, AgentAction.request_human_review): {InquiryState.human_review},
    (InquiryState.ready_to_route, AgentAction.route_inquiry_to_suppliers): {
        InquiryState.routed_to_suppliers,
        InquiryState.waiting_for_quotes,
    },
    (InquiryState.ready_to_route, AgentAction.cancel_inquiry): {InquiryState.cancelled},
    (InquiryState.ready_to_route, AgentAction.request_human_review): {InquiryState.human_review},
    (InquiryState.routed_to_suppliers, AgentAction.schedule_supplier_followup): {
        InquiryState.waiting_for_quotes,
    },
    (InquiryState.routed_to_suppliers, AgentAction.wait): {InquiryState.waiting_for_quotes},
    (InquiryState.routed_to_suppliers, AgentAction.cancel_inquiry): {InquiryState.cancelled},
    (InquiryState.routed_to_suppliers, AgentAction.request_human_review): {InquiryState.human_review},
    (InquiryState.waiting_for_quotes, AgentAction.ask_supplier_clarification): {
        InquiryState.quote_incomplete,
    },
    (InquiryState.waiting_for_quotes, AgentAction.generate_quote_summary): {
        InquiryState.quotes_ready,
    },
    (InquiryState.waiting_for_quotes, AgentAction.expire_inquiry): {InquiryState.expired},
    (InquiryState.waiting_for_quotes, AgentAction.request_human_review): {InquiryState.human_review},
    (InquiryState.quote_incomplete, AgentAction.save_quote): {InquiryState.waiting_for_quotes},
    (InquiryState.quote_incomplete, AgentAction.request_human_review): {InquiryState.human_review},
    (InquiryState.quotes_ready, AgentAction.send_quote_summary_to_buyer): {
        InquiryState.buyer_reviewing,
    },
    (InquiryState.quotes_ready, AgentAction.ask_buyer_decision): {InquiryState.buyer_reviewing},
    (InquiryState.quotes_ready, AgentAction.request_human_review): {InquiryState.human_review},
    (InquiryState.buyer_reviewing, AgentAction.ask_buyer_decision): {
        InquiryState.supplier_selected,
        InquiryState.closed,
        InquiryState.cancelled,
    },
    (InquiryState.buyer_reviewing, AgentAction.route_backup_suppliers): {
        InquiryState.ready_to_route,
        InquiryState.waiting_for_quotes,
    },
    (InquiryState.buyer_reviewing, AgentAction.cancel_inquiry): {InquiryState.cancelled},
    (InquiryState.buyer_reviewing, AgentAction.request_human_review): {InquiryState.human_review},
    (InquiryState.supplier_selected, AgentAction.log_agent_action): {InquiryState.closed},
}


class YaarStateMachine:
    # Deterministic workflow guard used before any agent-selected action can mutate state.
    def validate(self, request: StateTransitionRequest) -> StateTransitionResult:
        if request.current_state in TERMINAL_STATES and request.action != AgentAction.log_agent_action:
            return self._blocked(request, f"{request.current_state.value} is terminal.")

        if not is_action_allowed(request.current_state, request.action):
            return self._blocked(
                request,
                f"{request.action.value} is not allowed in {request.current_state.value}.",
            )

        target_state = request.target_state or self.default_target(request.current_state, request.action)
        allowed_targets = self.allowed_targets(request.current_state, request.action)

        if allowed_targets and target_state not in allowed_targets:
            allowed = ", ".join(sorted(state.value for state in allowed_targets))
            return self._blocked(
                request,
                f"{request.action.value} from {request.current_state.value} can only move to: {allowed}.",
            )

        return StateTransitionResult(
            allowed=True,
            current_state=request.current_state,
            action=request.action,
            next_state=target_state,
            reason="Action and transition are allowed.",
            allowed_actions=allowed_action_names(target_state),
        )

    def allowed_targets(self, state: InquiryState, action: AgentAction) -> set[InquiryState]:
        # Empty set means the action is allowed but should keep the current state.
        return ACTION_TARGETS.get((state, action), set())

    def default_target(self, state: InquiryState, action: AgentAction) -> InquiryState:
        # Use a deterministic default when callers do not request a target explicitly.
        targets = self.allowed_targets(state, action)
        if not targets:
            return state
        preferred_order = [
            InquiryState.registered,
            InquiryState.draft_inquiry,
            InquiryState.missing_specs,
            InquiryState.ready_to_route,
            InquiryState.routed_to_suppliers,
            InquiryState.waiting_for_quotes,
            InquiryState.quote_incomplete,
            InquiryState.quotes_ready,
            InquiryState.buyer_reviewing,
            InquiryState.supplier_selected,
            InquiryState.closed,
            InquiryState.cancelled,
            InquiryState.expired,
            InquiryState.human_review,
        ]
        for candidate in preferred_order:
            if candidate in targets:
                return candidate
        return sorted(targets, key=lambda value: value.value)[0]

    def _blocked(self, request: StateTransitionRequest, reason: str) -> StateTransitionResult:
        # Blocked transitions return the same state and list legal actions for recovery.
        return StateTransitionResult(
            allowed=False,
            current_state=request.current_state,
            action=request.action,
            next_state=request.current_state,
            reason=reason,
            allowed_actions=allowed_action_names(request.current_state),
        )
