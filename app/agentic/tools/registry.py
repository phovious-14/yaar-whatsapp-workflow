from dataclasses import dataclass

from pydantic import BaseModel, ValidationError

from app.agentic.actions import AgentAction, InquiryState
from app.agentic.schemas import StateTransitionRequest, ToolObservation
from app.agentic.state_machine import YaarStateMachine
from app.agentic.tools.contracts import TOOL_INPUT_MODELS, ToolExecutionStatus


@dataclass(frozen=True)
class ToolSpec:
    # ToolSpec binds an agent action to its strict input schema.
    action: AgentAction
    input_model: type[BaseModel]
    side_effect: bool
    description: str


TOOL_SPECS: dict[AgentAction, ToolSpec] = {
    action: ToolSpec(
        action=action,
        input_model=input_model,
        side_effect=action
        not in {
            AgentAction.get_user_by_phone,
            AgentAction.get_current_state,
            AgentAction.extract_inquiry_fields,
            AgentAction.check_missing_specs,
            AgentAction.find_relevant_suppliers,
            AgentAction.check_supplier_limits,
            AgentAction.parse_supplier_quote,
            AgentAction.generate_quote_summary,
            AgentAction.wait,
        },
        description=f"Typed contract for {action.value}.",
    )
    for action, input_model in TOOL_INPUT_MODELS.items()
}


class ToolRegistry:
    # Registry validates action permission and Pydantic input before implementation exists.
    def __init__(self, state_machine: YaarStateMachine | None = None) -> None:
        self.state_machine = state_machine or YaarStateMachine()

    def spec_for(self, action: AgentAction) -> ToolSpec:
        return TOOL_SPECS[action]

    def validate_input(self, action: AgentAction, payload: dict) -> BaseModel:
        return self.spec_for(action).input_model.model_validate(payload)

    def dry_run(
        self,
        state: InquiryState,
        action: AgentAction,
        payload: dict,
        target_state: InquiryState | None = None,
    ) -> ToolObservation:
        transition = self.state_machine.validate(
            StateTransitionRequest(current_state=state, action=action, target_state=target_state)
        )
        if not transition.allowed:
            return ToolObservation(
                state=transition.next_state,
                status="blocked",
                error=transition.reason,
                next_possible_actions=transition.allowed_actions,
            )

        try:
            validated = self.validate_input(action, payload)
        except ValidationError as exc:
            return ToolObservation(
                state=state,
                status="failed",
                error=exc.errors()[0]["msg"],
                next_possible_actions=transition.allowed_actions,
            )

        return ToolObservation(
            state=transition.next_state,
            status="blocked",
            output_json={
                "tool_status": ToolExecutionStatus.not_implemented.value,
                "action": action.value,
                "validated_input": validated.model_dump(mode="json"),
                "side_effect": self.spec_for(action).side_effect,
            },
            error="Tool implementation is not connected yet.",
            next_possible_actions=transition.allowed_actions,
        )
