from dataclasses import dataclass

from app.agentic.actions import AgentAction, InquiryState
from app.agentic.router_agent import MessageRouterAgent, RouterAgentInput
from app.agentic.schemas import AgentContext, AgentDecision, StateTransitionRequest, ToolObservation
from app.agentic.state_machine import YaarStateMachine
from app.core.config import settings


@dataclass(frozen=True)
class RuntimeResult:
    # The worker will later use this result to decide whether to send WhatsApp output.
    handled: bool
    observations: list[ToolObservation]


class AgenticWorkflowRuntime:
    # Thin orchestrator: ADK proposes actions, Yaar validates state, tools execute later.
    def __init__(
        self,
        max_steps: int | None = None,
        state_machine: YaarStateMachine | None = None,
        router: MessageRouterAgent | None = None,
    ) -> None:
        self.max_steps = max_steps or settings.max_steps_per_message
        self.state_machine = state_machine or YaarStateMachine()
        self.router = router or MessageRouterAgent()

    async def run(self, context: AgentContext, message_text: str | None) -> RuntimeResult:
        # Step 1 intentionally does not execute product workflow tools yet.
        if not settings.agentic_workflow_enabled:
            return RuntimeResult(handled=False, observations=[])

        routed = self.router.classify(
            RouterAgentInput(
                message_text=message_text,
                role=context.role,
                current_state=context.current_state,
                language=context.language,
                metadata=context.metadata,
            )
        )
        decision = AgentDecision(
            action=AgentAction.request_human_review,
            reason="Agentic runtime is enabled but tool execution is not implemented yet.",
            input_json={"message_text": message_text, "router": routed.model_dump(mode="json")},
        )
        observation = self._observe_blocked_decision(context.current_state, decision)
        observation.output_json = {**observation.output_json, "router": routed.model_dump(mode="json")}
        return RuntimeResult(handled=True, observations=[observation])

    def _observe_blocked_decision(self, state: InquiryState, decision: AgentDecision) -> ToolObservation:
        # Even placeholder decisions pass through the same safety gate.
        transition = self.state_machine.validate(
            StateTransitionRequest(current_state=state, action=decision.action)
        )
        if not transition.allowed:
            return ToolObservation(
                state=state,
                status="blocked",
                error=transition.reason,
                next_possible_actions=transition.allowed_actions,
            )
        return ToolObservation(
            state=transition.next_state,
            status="blocked",
            output_json={"reason": decision.reason},
            next_possible_actions=transition.allowed_actions,
        )
