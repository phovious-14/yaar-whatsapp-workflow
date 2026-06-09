from datetime import UTC, datetime, timedelta

from app.agentic.actions import AgentAction, InquiryState
from app.agentic.recovery import (
    InquiryRecoverySnapshot,
    MessageRecoverySnapshot,
    RecoveryDecisionType,
    RecoveryPolicy,
    RecoveryPolicyInput,
    SupplierRouteRecoverySnapshot,
)


NOW = datetime(2026, 6, 9, 12, 0, tzinfo=UTC)


def test_recovery_policy_expires_open_inquiry_after_expiry_time() -> None:
    output = RecoveryPolicy().evaluate(
        RecoveryPolicyInput(
            now=NOW,
            inquiries=[
                InquiryRecoverySnapshot(
                    inquiry_id="inq-1",
                    state=InquiryState.waiting_for_quotes,
                    expires_at=NOW - timedelta(minutes=1),
                )
            ],
        )
    )

    assert output.decisions[0].decision_type == RecoveryDecisionType.expire_inquiry
    assert output.decisions[0].action == AgentAction.expire_inquiry
    assert output.decisions[0].payload["reason"] == "quote_window_expired"


def test_recovery_policy_skips_terminal_expired_inquiry() -> None:
    output = RecoveryPolicy().evaluate(
        RecoveryPolicyInput(
            now=NOW,
            inquiries=[
                InquiryRecoverySnapshot(
                    inquiry_id="inq-1",
                    state=InquiryState.closed,
                    expires_at=NOW - timedelta(minutes=1),
                )
            ],
        )
    )

    assert output.decisions == []


def test_recovery_policy_follows_up_urgent_supplier_after_threshold() -> None:
    output = RecoveryPolicy().evaluate(
        RecoveryPolicyInput(
            now=NOW,
            inquiries=[
                InquiryRecoverySnapshot(
                    inquiry_id="inq-1",
                    state=InquiryState.waiting_for_quotes,
                    metadata={"urgency": "today"},
                )
            ],
            supplier_routes=[
                SupplierRouteRecoverySnapshot(
                    inquiry_id="inq-1",
                    supplier_id="sup-1",
                    status="sent",
                    sent_at=NOW - timedelta(minutes=21),
                    retry_count=0,
                )
            ],
        )
    )

    assert output.decisions[0].decision_type == RecoveryDecisionType.follow_up_supplier
    assert output.decisions[0].action == AgentAction.follow_up_supplier
    assert output.decisions[0].payload["attempt"] == 1


def test_recovery_policy_waits_before_standard_followup_threshold() -> None:
    output = RecoveryPolicy().evaluate(
        RecoveryPolicyInput(
            now=NOW,
            inquiries=[InquiryRecoverySnapshot(inquiry_id="inq-1", state=InquiryState.waiting_for_quotes)],
            supplier_routes=[
                SupplierRouteRecoverySnapshot(
                    inquiry_id="inq-1",
                    supplier_id="sup-1",
                    status="sent",
                    sent_at=NOW - timedelta(minutes=30),
                )
            ],
        )
    )

    assert output.decisions == []


def test_recovery_policy_retries_failed_route_until_budget() -> None:
    output = RecoveryPolicy().evaluate(
        RecoveryPolicyInput(
            now=NOW,
            supplier_routes=[
                SupplierRouteRecoverySnapshot(
                    inquiry_id="inq-1",
                    supplier_id="sup-1",
                    status="failed",
                    retry_count=2,
                    last_error="401",
                )
            ],
        )
    )

    assert output.decisions[0].decision_type == RecoveryDecisionType.retry_supplier_delivery
    assert output.decisions[0].payload["retry_count"] == 3


def test_recovery_policy_escalates_failed_route_after_budget() -> None:
    output = RecoveryPolicy().evaluate(
        RecoveryPolicyInput(
            now=NOW,
            supplier_routes=[
                SupplierRouteRecoverySnapshot(
                    inquiry_id="inq-1",
                    supplier_id="sup-1",
                    status="failed",
                    retry_count=3,
                    last_error="401",
                )
            ],
        )
    )

    assert output.decisions[0].decision_type == RecoveryDecisionType.request_human_review
    assert output.decisions[0].action == AgentAction.request_human_review


def test_recovery_policy_recovers_failed_outbound_messages() -> None:
    output = RecoveryPolicy().evaluate(
        RecoveryPolicyInput(
            now=NOW,
            messages=[
                MessageRecoverySnapshot(
                    message_id="msg-1",
                    direction="outbound",
                    provider_status="failed",
                    retry_count=1,
                )
            ],
        )
    )

    assert output.decisions[0].action == AgentAction.recover_unprocessed_messages
    assert output.decisions[0].payload["message_id"] == "msg-1"
