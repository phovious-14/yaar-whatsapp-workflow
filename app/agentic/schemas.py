from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agentic.actions import AgentAction, InquiryState


class AgentContext(BaseModel):
    # Minimal context passed into the ADK-backed agent runtime.
    whatsapp_message_id: str | None = None
    phone_e164: str
    current_state: InquiryState
    active_inquiry_id: str | None = None
    role: Literal["unknown", "buyer", "supplier", "both"] = "unknown"
    language: str = "en"
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentDecision(BaseModel):
    # Model output is only a requested action, not permission to execute it.
    action: AgentAction
    reason: str = Field(min_length=1, max_length=500)
    input_json: dict[str, Any] = Field(default_factory=dict)


class ToolObservation(BaseModel):
    # Tools return compact observations instead of raw database/private payloads.
    state: InquiryState
    status: Literal["ok", "blocked", "failed"]
    output_json: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    next_possible_actions: list[str] = Field(default_factory=list)


class AgentStepLog(BaseModel):
    # This mirrors the future agent_runs table at the application boundary.
    action_name: AgentAction
    input_json: dict[str, Any] = Field(default_factory=dict)
    output_json: dict[str, Any] = Field(default_factory=dict)
    status: Literal["pending", "ok", "failed", "blocked"] = "pending"
    error: str | None = None


class StateTransitionRequest(BaseModel):
    # Runtime asks the state machine to validate an action and optional target state.
    current_state: InquiryState
    action: AgentAction
    target_state: InquiryState | None = None


class StateTransitionResult(BaseModel):
    # Every state decision is explicit so unsafe agent/tool requests are explainable.
    allowed: bool
    current_state: InquiryState
    action: AgentAction
    next_state: InquiryState
    reason: str
    allowed_actions: list[str] = Field(default_factory=list)
