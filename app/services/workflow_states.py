from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from app.models.inquiry import InquiryStatus
from app.models.supplier_delivery import InquirySupplierRouteStatus


class WorkflowTone(StrEnum):
    action = "action"
    routing = "routing"
    ready = "ready"
    locked = "locked"
    blocked = "blocked"
    muted = "muted"


@dataclass(frozen=True)
class WorkflowStateProjection:
    state: str
    label: str
    next_action: str
    tone: WorkflowTone
    terminal: bool = False


def _value(value) -> str:
    return value.value if hasattr(value, "value") else str(value or "")


def project_inquiry_state(
    status: InquiryStatus | str,
    *,
    audience: Literal["buyer", "supplier"],
    routing_outcome: str | None = None,
    route_status: InquirySupplierRouteStatus | str | None = None,
    supplier_id: str | None = None,
    confirmed_supplier_id: str | None = None,
) -> WorkflowStateProjection:
    inquiry_status = _value(status)
    route = _value(route_status)

    if audience == "buyer":
        if routing_outcome == "no_suppliers_found":
            return WorkflowStateProjection(
                "no_suppliers_found",
                "No supplier found",
                "Review request details or delivery area",
                WorkflowTone.action,
            )
        if inquiry_status in {InquiryStatus.draft_inquiry, InquiryStatus.missing_specs}:
            return WorkflowStateProjection(
                "needs_details", "Needs details", "Complete missing specifications", WorkflowTone.action
            )
        if inquiry_status == InquiryStatus.human_review:
            return WorkflowStateProjection(
                "team_review", "Yaar team review", "Yaar is checking this request", WorkflowTone.routing
            )
        if inquiry_status == InquiryStatus.ready_to_route:
            return WorkflowStateProjection(
                "ready_to_send", "Ready to send", "Review and send to suppliers", WorkflowTone.action
            )
        if inquiry_status in {
            InquiryStatus.routed_to_suppliers,
            InquiryStatus.waiting_for_quotes,
            InquiryStatus.quote_incomplete,
        }:
            return WorkflowStateProjection(
                "matching", "Finding quotes", "Waiting for supplier quotes", WorkflowTone.routing
            )
        if inquiry_status in {InquiryStatus.quotes_ready, InquiryStatus.buyer_reviewing}:
            return WorkflowStateProjection(
                "quotes_ready", "Quotes ready", "Compare supplier quotes", WorkflowTone.ready
            )
        if inquiry_status == InquiryStatus.supplier_selected:
            return WorkflowStateProjection(
                "confirmed", "Supplier confirmed", "View confirmed supplier", WorkflowTone.locked, True
            )
        if inquiry_status == InquiryStatus.cancelled:
            return WorkflowStateProjection(
                "cancelled", "Cancelled", "View request history", WorkflowTone.blocked, True
            )
        if inquiry_status == InquiryStatus.expired:
            return WorkflowStateProjection(
                "expired", "Expired", "Order again or view history", WorkflowTone.blocked, True
            )
        return WorkflowStateProjection(
            "closed", "Closed", "View request history", WorkflowTone.muted, True
        )

    if inquiry_status == InquiryStatus.supplier_selected:
        if confirmed_supplier_id and supplier_id == confirmed_supplier_id:
            return WorkflowStateProjection("won", "Won", "Contact the buyer", WorkflowTone.ready, True)
        return WorkflowStateProjection("closed", "Not selected", "View outcome", WorkflowTone.muted, True)
    if inquiry_status in {InquiryStatus.closed, InquiryStatus.cancelled, InquiryStatus.expired}:
        return WorkflowStateProjection("closed", "Closed", "View outcome", WorkflowTone.muted, True)
    if route in {
        InquirySupplierRouteStatus.declined,
        InquirySupplierRouteStatus.no_response,
        InquirySupplierRouteStatus.expired,
    }:
        label = "Passed" if route == InquirySupplierRouteStatus.declined else "Closed"
        return WorkflowStateProjection("closed", label, "View outcome", WorkflowTone.muted, True)
    if route == InquirySupplierRouteStatus.replied:
        return WorkflowStateProjection(
            "quote_submitted", "Quote submitted", "Track buyer decision", WorkflowTone.routing
        )
    if route in {
        InquirySupplierRouteStatus.queued,
        InquirySupplierRouteStatus.failed,
    } and inquiry_status in {
        InquiryStatus.routed_to_suppliers,
        InquiryStatus.waiting_for_quotes,
        InquiryStatus.quote_incomplete,
        InquiryStatus.quotes_ready,
        InquiryStatus.buyer_reviewing,
    }:
        return WorkflowStateProjection(
            "response_needed",
            "Response needed",
            "Open this lead in the app and respond",
            WorkflowTone.action,
        )
    if route == InquirySupplierRouteStatus.sent and inquiry_status in {
        InquiryStatus.routed_to_suppliers,
        InquiryStatus.waiting_for_quotes,
        InquiryStatus.quote_incomplete,
        InquiryStatus.quotes_ready,
        InquiryStatus.buyer_reviewing,
    }:
        return WorkflowStateProjection(
            "response_needed", "Response needed", "Open lead and respond", WorkflowTone.action
        )
    return WorkflowStateProjection("closed", "Closed", "View outcome", WorkflowTone.muted, True)
