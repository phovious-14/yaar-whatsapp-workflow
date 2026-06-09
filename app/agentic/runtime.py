from dataclasses import dataclass

from app.agentic.actions import AgentAction, InquiryState
from app.agentic.inquiry_extractor import InquiryExtractionInput, InquiryExtractorAgent
from app.agentic.quote_parser import SupplierQuoteParseInput, SupplierQuoteParserAgent
from app.agentic.quote_summarizer import (
    BuyerQuoteSummaryInput,
    BuyerQuoteSummarizerAgent,
    parsed_quote_from_dict,
)
from app.agentic.recovery import RecoveryPolicy, RecoveryPolicyInput
from app.agentic.router_agent import MessageIntent, MessageRouterAgent, RouterAgentInput
from app.agentic.schemas import AgentContext, AgentDecision, StateTransitionRequest, ToolObservation
from app.agentic.state_machine import YaarStateMachine
from app.agentic.supplier_matcher import SupplierMatcher, SupplierMatchInput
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
        inquiry_extractor: InquiryExtractorAgent | None = None,
        supplier_matcher: SupplierMatcher | None = None,
        quote_parser: SupplierQuoteParserAgent | None = None,
        quote_summarizer: BuyerQuoteSummarizerAgent | None = None,
        recovery_policy: RecoveryPolicy | None = None,
    ) -> None:
        self.max_steps = max_steps or settings.max_steps_per_message
        self.state_machine = state_machine or YaarStateMachine()
        self.router = router or MessageRouterAgent()
        self.inquiry_extractor = inquiry_extractor or InquiryExtractorAgent()
        self.supplier_matcher = supplier_matcher or SupplierMatcher()
        self.quote_parser = quote_parser or SupplierQuoteParserAgent()
        self.quote_summarizer = quote_summarizer or BuyerQuoteSummarizerAgent()
        self.recovery_policy = recovery_policy or RecoveryPolicy()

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
        if "recovery" in context.metadata:
            recovery_output = self.recovery_policy.evaluate(
                RecoveryPolicyInput.model_validate(context.metadata["recovery"])
            )
            observation.output_json["recovery"] = recovery_output.model_dump(mode="json")
        if message_text and routed.intent in {MessageIntent.new_inquiry, MessageIntent.clarification_answer}:
            intake_plan = self.inquiry_extractor.build_intake_plan(
                InquiryExtractionInput(raw_message=message_text, language=context.language)
            )
            observation.output_json["inquiry_intake"] = intake_plan.model_dump(mode="json")
            if intake_plan.ready_to_route:
                match_result = self.supplier_matcher.find_matches(
                    SupplierMatchInput(
                        product_category=intake_plan.extraction.product_category,
                        product_key=intake_plan.extraction.product_key,
                        structured_json=intake_plan.extraction.structured_json,
                        location=intake_plan.extraction.structured_json.get("location"),
                    ),
                    self.supplier_matcher.seed_candidates(),
                )
                observation.output_json["supplier_matches"] = match_result.model_dump(mode="json")
        if message_text and routed.intent == MessageIntent.supplier_quote_response:
            quote_parse = self.quote_parser.parse(
                SupplierQuoteParseInput(
                    inquiry_id=context.active_inquiry_id or "unknown",
                    supplier_id=context.metadata.get("supplier_id") or context.phone_e164,
                    raw_reply=message_text,
                    inquiry_context=context.metadata.get("inquiry_context", {}),
                    language=context.language,
                )
            )
            observation.output_json["supplier_quote_parse"] = quote_parse.model_dump(mode="json")
            quote_history = context.metadata.get("parsed_quotes", [])
            if quote_history:
                parsed_quotes = [
                    parsed_quote_from_dict(
                        quote_data,
                        quote_id=quote_data.get("quote_id") or f"quote-{index}",
                        supplier_id=quote_data.get("supplier_id") or f"supplier-{index}",
                        supplier_label=quote_data.get("supplier_label"),
                    )
                    for index, quote_data in enumerate(quote_history, start=1)
                ]
                parsed_quotes.append(
                    parsed_quote_from_dict(
                        quote_parse.model_dump(mode="json"),
                        quote_id=context.metadata.get("quote_id") or "latest",
                        supplier_id=context.metadata.get("supplier_id") or context.phone_e164,
                        supplier_label=context.metadata.get("supplier_label"),
                    )
                )
                quote_summary = self.quote_summarizer.summarize(
                    BuyerQuoteSummaryInput(
                        inquiry_id=context.active_inquiry_id or "unknown",
                        product_label=context.metadata.get("product_label"),
                        quotes=parsed_quotes,
                        include_supplier_identity=bool(context.metadata.get("include_supplier_identity")),
                    )
                )
                observation.output_json["buyer_quote_summary"] = quote_summary.model_dump(mode="json")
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
