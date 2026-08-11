from app.models.inquiry import Inquiry, InquiryStatus
from app.services.inquiry_scope import classify_inquiry_scope


TERMINAL_INQUIRY_STATUSES = {
    InquiryStatus.supplier_selected,
    InquiryStatus.closed,
    InquiryStatus.cancelled,
    InquiryStatus.expired,
}

ROUTABLE_INQUIRY_STATUSES = {
    InquiryStatus.draft_inquiry,
    InquiryStatus.missing_specs,
    InquiryStatus.ready_to_route,
    InquiryStatus.human_review,
}


def routing_block_reason(inquiry: Inquiry) -> str | None:
    if inquiry.status in TERMINAL_INQUIRY_STATUSES:
        return "This inquiry is already closed"
    if inquiry.status not in ROUTABLE_INQUIRY_STATUSES:
        return "This inquiry has already been routed"
    if inquiry.missing_fields:
        return f"Answer the remaining specification: {inquiry.missing_fields[0]}"
    metadata = inquiry.metadata_json or {}
    decision = classify_inquiry_scope(
        inquiry.raw_message,
        product_key=metadata.get("product_key"),
        product_category=metadata.get("product_category"),
        product_name=metadata.get("product_name"),
    )
    if decision.status != "in_scope":
        return "This request needs Yaar review before it can be sent to suppliers"
    if metadata.get("needs_human_review") is True:
        return "This request needs Yaar review before it can be sent to suppliers"
    return None


def mark_scope_metadata(inquiry: Inquiry) -> str:
    metadata = dict(inquiry.metadata_json or {})
    decision = classify_inquiry_scope(
        inquiry.raw_message,
        product_key=metadata.get("product_key"),
        product_category=metadata.get("product_category"),
        product_name=metadata.get("product_name"),
    )
    metadata["scope_status"] = decision.status
    metadata["scope_reason"] = decision.reason
    inquiry.metadata_json = metadata
    return decision.status
