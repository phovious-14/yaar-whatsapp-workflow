from enum import StrEnum


class InquiryState(StrEnum):
    # User exists but has not selected a stable buyer/supplier role.
    new_user = "new_user"
    # User has a saved role and can start workflow actions.
    registered = "registered"
    # Buyer has started an inquiry but it is not ready for suppliers.
    draft_inquiry = "draft_inquiry"
    # Buyer needs to answer product-specific questions.
    missing_specs = "missing_specs"
    # Inquiry has enough structured fields to route safely.
    ready_to_route = "ready_to_route"
    # Supplier fanout has started.
    routed_to_suppliers = "routed_to_suppliers"
    # Yaar is waiting for supplier quote replies.
    waiting_for_quotes = "waiting_for_quotes"
    # At least one supplier quote needs clarification.
    quote_incomplete = "quote_incomplete"
    # Buyer can review summarized supplier options.
    quotes_ready = "quotes_ready"
    # Buyer is choosing what to do next.
    buyer_reviewing = "buyer_reviewing"
    # Buyer selected one supplier option.
    supplier_selected = "supplier_selected"
    # Workflow ended successfully or administratively.
    closed = "closed"
    # Buyer or admin cancelled the inquiry.
    cancelled = "cancelled"
    # Inquiry timed out.
    expired = "expired"
    # A human must review before the workflow continues.
    human_review = "human_review"


class AgentAction(StrEnum):
    # User/account actions.
    get_user_by_phone = "get_user_by_phone"
    register_user = "register_user"
    set_user_role = "set_user_role"
    switch_role = "switch_role"
    get_current_state = "get_current_state"

    # Inquiry actions.
    create_inquiry = "create_inquiry"
    extract_inquiry_fields = "extract_inquiry_fields"
    check_missing_specs = "check_missing_specs"
    ask_missing_spec = "ask_missing_spec"
    update_inquiry_fields = "update_inquiry_fields"
    mark_ready_to_route = "mark_ready_to_route"
    cancel_inquiry = "cancel_inquiry"

    # Supplier routing actions.
    create_supplier_profile = "create_supplier_profile"
    update_supplier_profile = "update_supplier_profile"
    find_relevant_suppliers = "find_relevant_suppliers"
    check_supplier_limits = "check_supplier_limits"
    route_inquiry_to_suppliers = "route_inquiry_to_suppliers"
    route_backup_suppliers = "route_backup_suppliers"

    # Quote actions.
    parse_supplier_quote = "parse_supplier_quote"
    ask_supplier_clarification = "ask_supplier_clarification"
    save_quote = "save_quote"
    generate_quote_summary = "generate_quote_summary"
    send_quote_summary_to_buyer = "send_quote_summary_to_buyer"
    ask_buyer_decision = "ask_buyer_decision"

    # Loop/recovery actions.
    schedule_supplier_followup = "schedule_supplier_followup"
    follow_up_supplier = "follow_up_supplier"
    expire_inquiry = "expire_inquiry"
    request_human_review = "request_human_review"
    log_agent_action = "log_agent_action"
    recover_unprocessed_messages = "recover_unprocessed_messages"
    wait = "wait"


# The state machine is the law: agents can only request actions allowed here.
ALLOWED_ACTIONS: dict[InquiryState, set[AgentAction]] = {
    InquiryState.new_user: {
        AgentAction.get_user_by_phone,
        AgentAction.register_user,
        AgentAction.set_user_role,
        AgentAction.get_current_state,
        AgentAction.request_human_review,
    },
    InquiryState.registered: {
        AgentAction.get_current_state,
        AgentAction.switch_role,
        AgentAction.create_inquiry,
        AgentAction.create_supplier_profile,
        AgentAction.update_supplier_profile,
        AgentAction.request_human_review,
    },
    InquiryState.draft_inquiry: {
        AgentAction.extract_inquiry_fields,
        AgentAction.check_missing_specs,
        AgentAction.update_inquiry_fields,
        AgentAction.ask_missing_spec,
        AgentAction.mark_ready_to_route,
        AgentAction.cancel_inquiry,
        AgentAction.request_human_review,
    },
    InquiryState.missing_specs: {
        AgentAction.ask_missing_spec,
        AgentAction.update_inquiry_fields,
        AgentAction.check_missing_specs,
        AgentAction.mark_ready_to_route,
        AgentAction.cancel_inquiry,
        AgentAction.request_human_review,
    },
    InquiryState.ready_to_route: {
        AgentAction.find_relevant_suppliers,
        AgentAction.check_supplier_limits,
        AgentAction.route_inquiry_to_suppliers,
        AgentAction.cancel_inquiry,
        AgentAction.request_human_review,
    },
    InquiryState.routed_to_suppliers: {
        AgentAction.schedule_supplier_followup,
        AgentAction.wait,
        AgentAction.cancel_inquiry,
        AgentAction.request_human_review,
    },
    InquiryState.waiting_for_quotes: {
        AgentAction.parse_supplier_quote,
        AgentAction.save_quote,
        AgentAction.ask_supplier_clarification,
        AgentAction.route_backup_suppliers,
        AgentAction.generate_quote_summary,
        AgentAction.expire_inquiry,
        AgentAction.wait,
        AgentAction.request_human_review,
    },
    InquiryState.quote_incomplete: {
        AgentAction.ask_supplier_clarification,
        AgentAction.parse_supplier_quote,
        AgentAction.save_quote,
        AgentAction.request_human_review,
    },
    InquiryState.quotes_ready: {
        AgentAction.generate_quote_summary,
        AgentAction.send_quote_summary_to_buyer,
        AgentAction.ask_buyer_decision,
        AgentAction.request_human_review,
    },
    InquiryState.buyer_reviewing: {
        AgentAction.ask_buyer_decision,
        AgentAction.route_backup_suppliers,
        AgentAction.cancel_inquiry,
        AgentAction.request_human_review,
    },
    InquiryState.supplier_selected: {
        AgentAction.log_agent_action,
        AgentAction.request_human_review,
    },
    InquiryState.closed: {AgentAction.log_agent_action},
    InquiryState.cancelled: {AgentAction.log_agent_action},
    InquiryState.expired: {AgentAction.log_agent_action},
    InquiryState.human_review: {
        AgentAction.log_agent_action,
        AgentAction.request_human_review,
    },
}


def is_action_allowed(state: InquiryState, action: AgentAction) -> bool:
    # Central helper used by runtime and tests before any side effect can happen.
    return action in ALLOWED_ACTIONS.get(state, set())


def allowed_action_names(state: InquiryState) -> list[str]:
    # Compact observation-friendly list for prompts and admin diagnostics.
    return sorted(action.value for action in ALLOWED_ACTIONS.get(state, set()))
