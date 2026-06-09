from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from app.agentic.actions import AgentAction, InquiryState


class RecoveryDecisionType(StrEnum):
    expire_inquiry = "expire_inquiry"
    follow_up_supplier = "follow_up_supplier"
    retry_supplier_delivery = "retry_supplier_delivery"
    request_human_review = "request_human_review"
    wait = "wait"


class RecoveryDecision(BaseModel):
    decision_type: RecoveryDecisionType
    action: AgentAction
    inquiry_id: str | None = None
    supplier_id: str | None = None
    run_after_minutes: int | None = Field(default=None, ge=1, le=180)
    payload: dict[str, Any] = Field(default_factory=dict)
    reason: str


class InquiryRecoverySnapshot(BaseModel):
    inquiry_id: str
    state: InquiryState
    expires_at: datetime | None = None
    routed_at: datetime | None = None
    last_quote_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class SupplierRouteRecoverySnapshot(BaseModel):
    inquiry_id: str
    supplier_id: str
    status: str
    sent_at: datetime | None = None
    replied_at: datetime | None = None
    retry_count: int = Field(default=0, ge=0)
    last_error: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class MessageRecoverySnapshot(BaseModel):
    message_id: str
    inquiry_id: str | None = None
    supplier_id: str | None = None
    direction: str
    provider_status: str
    retry_count: int = Field(default=0, ge=0)
    error_message: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class RecoveryPolicyInput(BaseModel):
    now: datetime = Field(default_factory=lambda: datetime.now(UTC))
    inquiries: list[InquiryRecoverySnapshot] = Field(default_factory=list)
    supplier_routes: list[SupplierRouteRecoverySnapshot] = Field(default_factory=list)
    messages: list[MessageRecoverySnapshot] = Field(default_factory=list)


class RecoveryPolicyOutput(BaseModel):
    decisions: list[RecoveryDecision]
    checked_counts: dict[str, int]


class RecoveryPolicy:
    # Pure recovery planner. Workers can later execute these decisions with real tools.
    def __init__(
        self,
        urgent_followup_minutes: int = 20,
        standard_followup_minutes: int = 45,
        max_route_retries: int = 3,
    ) -> None:
        self.urgent_followup_minutes = urgent_followup_minutes
        self.standard_followup_minutes = standard_followup_minutes
        self.max_route_retries = max_route_retries

    def evaluate(self, request: RecoveryPolicyInput) -> RecoveryPolicyOutput:
        decisions: list[RecoveryDecision] = []
        decisions.extend(self._expired_inquiry_decisions(request.now, request.inquiries))
        decisions.extend(self._supplier_route_decisions(request.now, request.inquiries, request.supplier_routes))
        decisions.extend(self._message_retry_decisions(request.messages))
        return RecoveryPolicyOutput(
            decisions=decisions,
            checked_counts={
                "inquiries": len(request.inquiries),
                "supplier_routes": len(request.supplier_routes),
                "messages": len(request.messages),
            },
        )

    def _expired_inquiry_decisions(
        self,
        now: datetime,
        inquiries: list[InquiryRecoverySnapshot],
    ) -> list[RecoveryDecision]:
        terminal_states = {InquiryState.closed, InquiryState.cancelled, InquiryState.expired}
        decisions: list[RecoveryDecision] = []
        for inquiry in inquiries:
            if inquiry.state in terminal_states or inquiry.expires_at is None:
                continue
            if inquiry.expires_at <= now:
                decisions.append(
                    RecoveryDecision(
                        decision_type=RecoveryDecisionType.expire_inquiry,
                        action=AgentAction.expire_inquiry,
                        inquiry_id=inquiry.inquiry_id,
                        payload={"reason": "quote_window_expired"},
                        reason="Inquiry expiry time has passed.",
                    )
                )
        return decisions

    def _supplier_route_decisions(
        self,
        now: datetime,
        inquiries: list[InquiryRecoverySnapshot],
        routes: list[SupplierRouteRecoverySnapshot],
    ) -> list[RecoveryDecision]:
        inquiry_by_id = {inquiry.inquiry_id: inquiry for inquiry in inquiries}
        decisions: list[RecoveryDecision] = []
        for route in routes:
            if route.status in {"replied", "declined", "no_response"}:
                continue
            if route.status == "failed":
                decisions.append(self._failed_route_decision(route))
                continue

            inquiry = inquiry_by_id.get(route.inquiry_id)
            if route.status == "sent" and route.replied_at is None and route.sent_at:
                threshold = self._followup_threshold(inquiry)
                if route.sent_at + threshold <= now:
                    decisions.append(
                        RecoveryDecision(
                            decision_type=RecoveryDecisionType.follow_up_supplier,
                            action=AgentAction.follow_up_supplier,
                            inquiry_id=route.inquiry_id,
                            supplier_id=route.supplier_id,
                            run_after_minutes=1,
                            payload={"attempt": route.retry_count + 1},
                            reason="Supplier has not replied within follow-up threshold.",
                        )
                    )
        return decisions

    def _failed_route_decision(self, route: SupplierRouteRecoverySnapshot) -> RecoveryDecision:
        if route.retry_count < self.max_route_retries:
            return RecoveryDecision(
                decision_type=RecoveryDecisionType.retry_supplier_delivery,
                action=AgentAction.route_inquiry_to_suppliers,
                inquiry_id=route.inquiry_id,
                supplier_id=route.supplier_id,
                run_after_minutes=2,
                payload={"retry_count": route.retry_count + 1, "last_error": route.last_error},
                reason="Supplier delivery failed but retry budget remains.",
            )
        return RecoveryDecision(
            decision_type=RecoveryDecisionType.request_human_review,
            action=AgentAction.request_human_review,
            inquiry_id=route.inquiry_id,
            supplier_id=route.supplier_id,
            payload={"last_error": route.last_error},
            reason="Supplier delivery failed after retry budget.",
        )

    def _message_retry_decisions(self, messages: list[MessageRecoverySnapshot]) -> list[RecoveryDecision]:
        decisions: list[RecoveryDecision] = []
        for message in messages:
            if message.direction != "outbound" or message.provider_status != "failed":
                continue
            if message.retry_count < self.max_route_retries:
                decisions.append(
                    RecoveryDecision(
                        decision_type=RecoveryDecisionType.retry_supplier_delivery,
                        action=AgentAction.recover_unprocessed_messages,
                        inquiry_id=message.inquiry_id,
                        supplier_id=message.supplier_id,
                        run_after_minutes=2,
                        payload={"message_id": message.message_id, "retry_count": message.retry_count + 1},
                        reason="Outbound message failed and retry budget remains.",
                    )
                )
            else:
                decisions.append(
                    RecoveryDecision(
                        decision_type=RecoveryDecisionType.request_human_review,
                        action=AgentAction.request_human_review,
                        inquiry_id=message.inquiry_id,
                        supplier_id=message.supplier_id,
                        payload={"message_id": message.message_id, "error": message.error_message},
                        reason="Outbound message failed after retry budget.",
                    )
                )
        return decisions

    def _followup_threshold(self, inquiry: InquiryRecoverySnapshot | None) -> timedelta:
        urgency = str((inquiry.metadata if inquiry else {}).get("urgency", "")).lower()
        minutes = self.urgent_followup_minutes if urgency in {"urgent", "today"} else self.standard_followup_minutes
        return timedelta(minutes=minutes)
