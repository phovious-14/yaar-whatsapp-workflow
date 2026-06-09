from enum import StrEnum
from typing import Any, TypeAlias

from pydantic import BaseModel, Field, field_validator

from app.agentic.actions import AgentAction, InquiryState


class ToolExecutionStatus(StrEnum):
    # Placeholder tools are not allowed to mutate data until their implementation step.
    ok = "ok"
    blocked = "blocked"
    failed = "failed"
    not_implemented = "not_implemented"


class ToolResult(BaseModel):
    # Tool outputs are compact observations, not raw database rows or WhatsApp payloads.
    status: ToolExecutionStatus
    state: InquiryState | None = None
    output_json: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class EmptyToolInput(BaseModel):
    # Some recovery actions like wait do not need additional input.
    pass


class PhoneInput(BaseModel):
    # Phone numbers are stored in E.164-ish WhatsApp format without plus signs in Meta payloads.
    phone_e164: str = Field(min_length=8, max_length=24)


class UserRefInput(BaseModel):
    # Opaque IDs prevent tools from needing private user details.
    user_id: str = Field(min_length=1, max_length=80)


class InquiryRefInput(BaseModel):
    inquiry_id: str = Field(min_length=1, max_length=80)


class SupplierRefInput(BaseModel):
    supplier_id: str = Field(min_length=1, max_length=80)


class QuoteRefInput(BaseModel):
    quote_id: str = Field(min_length=1, max_length=80)


class RegisterUserInput(PhoneInput):
    display_name: str | None = Field(default=None, max_length=160)
    role: str = Field(default="unknown", pattern="^(unknown|buyer|supplier|both)$")
    language: str = Field(default="en", max_length=16)


class SetUserRoleInput(UserRefInput):
    role: str = Field(pattern="^(unknown|buyer|supplier|both)$")


class SwitchRoleInput(UserRefInput):
    target_role: str = Field(pattern="^(buyer|supplier)$")


class GetCurrentStateInput(UserRefInput):
    active_inquiry_id: str | None = Field(default=None, max_length=80)


class CreateInquiryInput(BaseModel):
    buyer_id: str = Field(min_length=1, max_length=80)
    raw_message: str = Field(min_length=1, max_length=4000)
    whatsapp_message_id: str | None = Field(default=None, max_length=160)
    language: str = Field(default="en", max_length=16)


class ExtractInquiryFieldsInput(BaseModel):
    raw_message: str = Field(min_length=1, max_length=4000)
    language: str = Field(default="auto", max_length=16)
    media_context: dict[str, Any] = Field(default_factory=dict)


class CheckMissingSpecsInput(BaseModel):
    product_category: str | None = Field(default=None, max_length=120)
    product_name: str | None = Field(default=None, max_length=160)
    structured_json: dict[str, Any] = Field(default_factory=dict)


class AskMissingSpecInput(InquiryRefInput):
    missing_fields: list[str] = Field(min_length=1, max_length=5)
    language: str = Field(default="en", max_length=16)

    @field_validator("missing_fields")
    @classmethod
    def clean_missing_fields(cls, value: list[str]) -> list[str]:
        # Ask a few fields at a time; giant bundles caused poor WhatsApp UX before.
        return [field.strip() for field in value if field.strip()]


class UpdateInquiryFieldsInput(InquiryRefInput):
    fields: dict[str, Any] = Field(min_length=1)
    source: str = Field(default="buyer_message", max_length=80)


class CancelInquiryInput(InquiryRefInput):
    reason: str = Field(default="user_cancelled", max_length=240)


class CreateSupplierProfileInput(UserRefInput):
    shop_name: str = Field(min_length=1, max_length=180)
    location: str | None = Field(default=None, max_length=180)
    categories: list[str] = Field(default_factory=list, max_length=20)
    products: list[str] = Field(default_factory=list, max_length=50)
    materials: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("categories", "products", "materials")
    @classmethod
    def clean_supplier_scope(cls, value: list[str]) -> list[str]:
        # Suppliers can choose "all" in WhatsApp onboarding to receive broad inquiry matches.
        cleaned = []
        for item in value:
            normalized = item.strip().lower()
            if normalized:
                cleaned.append("all" if normalized in {"all", "any", "*"} else item.strip())
        return cleaned


class UpdateSupplierProfileInput(SupplierRefInput):
    fields: dict[str, Any] = Field(min_length=1)


class FindRelevantSuppliersInput(InquiryRefInput):
    category: str | None = Field(default=None, max_length=120)
    product: str | None = Field(default=None, max_length=160)
    location: str | None = Field(default=None, max_length=180)
    structured_json: dict[str, Any] = Field(default_factory=dict)
    limit: int = Field(default=8, ge=1, le=8)


class CheckSupplierLimitsInput(InquiryRefInput):
    supplier_ids: list[str] = Field(min_length=1, max_length=8)


class RouteInquiryToSuppliersInput(InquiryRefInput):
    supplier_ids: list[str] = Field(min_length=1, max_length=8)
    message_preview: str | None = Field(default=None, max_length=1000)


class RouteBackupSuppliersInput(InquiryRefInput):
    exclude_supplier_ids: list[str] = Field(default_factory=list, max_length=20)
    limit: int = Field(default=3, ge=1, le=8)


class ParseSupplierQuoteInput(BaseModel):
    inquiry_id: str = Field(min_length=1, max_length=80)
    supplier_id: str = Field(min_length=1, max_length=80)
    raw_reply: str = Field(min_length=1, max_length=4000)
    inquiry_context: dict[str, Any] = Field(default_factory=dict)
    language: str = Field(default="auto", max_length=16)


class AskSupplierClarificationInput(BaseModel):
    inquiry_id: str = Field(min_length=1, max_length=80)
    supplier_id: str = Field(min_length=1, max_length=80)
    missing_fields: list[str] = Field(min_length=1, max_length=5)


class SaveQuoteInput(BaseModel):
    inquiry_id: str = Field(min_length=1, max_length=80)
    supplier_id: str = Field(min_length=1, max_length=80)
    raw_reply: str = Field(min_length=1, max_length=4000)
    structured_json: dict[str, Any] = Field(default_factory=dict)


class GenerateQuoteSummaryInput(InquiryRefInput):
    include_supplier_identity: bool = False


class SendQuoteSummaryToBuyerInput(InquiryRefInput):
    summary_text: str = Field(min_length=1, max_length=4000)


class AskBuyerDecisionInput(InquiryRefInput):
    options: list[str] = Field(min_length=1, max_length=4)


class ScheduleSupplierFollowupInput(BaseModel):
    inquiry_id: str = Field(min_length=1, max_length=80)
    supplier_id: str = Field(min_length=1, max_length=80)
    run_after_minutes: int = Field(ge=1, le=180)


class FollowUpSupplierInput(BaseModel):
    inquiry_id: str = Field(min_length=1, max_length=80)
    supplier_id: str = Field(min_length=1, max_length=80)
    attempt: int = Field(ge=1, le=2)


class ExpireInquiryInput(InquiryRefInput):
    reason: str = Field(default="timeout", max_length=240)


class RequestHumanReviewInput(BaseModel):
    reason: str = Field(min_length=1, max_length=500)
    inquiry_id: str | None = Field(default=None, max_length=80)
    user_id: str | None = Field(default=None, max_length=80)
    context: dict[str, Any] = Field(default_factory=dict)


class LogAgentActionInput(BaseModel):
    action_name: AgentAction
    status: str = Field(pattern="^(pending|ok|failed|blocked)$")
    input_json: dict[str, Any] = Field(default_factory=dict)
    output_json: dict[str, Any] = Field(default_factory=dict)
    error: str | None = Field(default=None, max_length=1000)


class RecoverUnprocessedMessagesInput(BaseModel):
    limit: int = Field(default=50, ge=1, le=500)


ToolInputModel: TypeAlias = type[BaseModel]


TOOL_INPUT_MODELS: dict[AgentAction, ToolInputModel] = {
    AgentAction.get_user_by_phone: PhoneInput,
    AgentAction.register_user: RegisterUserInput,
    AgentAction.set_user_role: SetUserRoleInput,
    AgentAction.switch_role: SwitchRoleInput,
    AgentAction.get_current_state: GetCurrentStateInput,
    AgentAction.create_inquiry: CreateInquiryInput,
    AgentAction.extract_inquiry_fields: ExtractInquiryFieldsInput,
    AgentAction.check_missing_specs: CheckMissingSpecsInput,
    AgentAction.ask_missing_spec: AskMissingSpecInput,
    AgentAction.update_inquiry_fields: UpdateInquiryFieldsInput,
    AgentAction.mark_ready_to_route: InquiryRefInput,
    AgentAction.cancel_inquiry: CancelInquiryInput,
    AgentAction.create_supplier_profile: CreateSupplierProfileInput,
    AgentAction.update_supplier_profile: UpdateSupplierProfileInput,
    AgentAction.find_relevant_suppliers: FindRelevantSuppliersInput,
    AgentAction.check_supplier_limits: CheckSupplierLimitsInput,
    AgentAction.route_inquiry_to_suppliers: RouteInquiryToSuppliersInput,
    AgentAction.route_backup_suppliers: RouteBackupSuppliersInput,
    AgentAction.parse_supplier_quote: ParseSupplierQuoteInput,
    AgentAction.ask_supplier_clarification: AskSupplierClarificationInput,
    AgentAction.save_quote: SaveQuoteInput,
    AgentAction.generate_quote_summary: GenerateQuoteSummaryInput,
    AgentAction.send_quote_summary_to_buyer: SendQuoteSummaryToBuyerInput,
    AgentAction.ask_buyer_decision: AskBuyerDecisionInput,
    AgentAction.schedule_supplier_followup: ScheduleSupplierFollowupInput,
    AgentAction.follow_up_supplier: FollowUpSupplierInput,
    AgentAction.expire_inquiry: ExpireInquiryInput,
    AgentAction.request_human_review: RequestHumanReviewInput,
    AgentAction.log_agent_action: LogAgentActionInput,
    AgentAction.recover_unprocessed_messages: RecoverUnprocessedMessagesInput,
    AgentAction.wait: EmptyToolInput,
}
