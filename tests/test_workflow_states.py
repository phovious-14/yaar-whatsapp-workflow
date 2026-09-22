from app.models.inquiry import InquiryStatus
from app.models.supplier_delivery import InquirySupplierRouteStatus
from app.services.workflow_states import project_inquiry_state


def test_buyer_projection_collapses_transport_states() -> None:
    assert project_inquiry_state(
        InquiryStatus.missing_specs,
        audience="buyer",
    ).state == "needs_details"
    assert project_inquiry_state(
        InquiryStatus.human_review,
        audience="buyer",
    ).state == "team_review"
    assert project_inquiry_state(
        InquiryStatus.waiting_for_quotes,
        audience="buyer",
    ).state == "matching"
    assert project_inquiry_state(
        InquiryStatus.buyer_reviewing,
        audience="buyer",
    ).state == "quotes_ready"


def test_buyer_projection_exposes_no_supplier_outcome() -> None:
    projection = project_inquiry_state(
        InquiryStatus.human_review,
        audience="buyer",
        routing_outcome="no_suppliers_found",
    )

    assert projection.state == "no_suppliers_found"
    assert projection.label == "No supplier found"
    assert projection.next_action == "Review request details or delivery area"
    assert projection.terminal is False


def test_supplier_projection_uses_route_and_selection_outcome() -> None:
    assert project_inquiry_state(
        InquiryStatus.waiting_for_quotes,
        audience="supplier",
        route_status=InquirySupplierRouteStatus.sent,
    ).state == "response_needed"
    assert project_inquiry_state(
        InquiryStatus.quotes_ready,
        audience="supplier",
        route_status=InquirySupplierRouteStatus.replied,
    ).state == "quote_submitted"
    assert project_inquiry_state(
        InquiryStatus.supplier_selected,
        audience="supplier",
        supplier_id="supplier-1",
        confirmed_supplier_id="supplier-1",
    ).state == "won"
    assert project_inquiry_state(
        InquiryStatus.supplier_selected,
        audience="supplier",
        supplier_id="supplier-2",
        confirmed_supplier_id="supplier-1",
    ).state == "closed"
