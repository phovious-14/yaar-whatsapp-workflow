from app.models.user import User, UserRole
from app.models.conversation import Conversation
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.quote import Quote
from app.schemas.interaction import OutboundInteraction, ReplyButton
from app.services.workflow_orchestrator import OutboundMessage, WorkflowOrchestrator, WorkflowResult
from app.workers import tasks
from app.workers.tasks import _interactive_fallback_text


def test_main_menu_has_production_options() -> None:
    service = WorkflowOrchestrator()
    user = User(phone="919999999999", role=UserRole.unknown)

    menu = service._main_menu(user)

    assert "Welcome to Yaar" in menu.body
    assert menu.buttons is None
    assert [row.id for row in menu.rows] == ["buyer_start", "supplier_start", "main_help", "main_feedback"]
    assert [row.title for row in menu.rows] == ["Buy / Source", "Supply", "Help", "Feedback"]


def test_main_menu_role_aware() -> None:
    service = WorkflowOrchestrator()
    
    # Buyer role
    buyer_user = User(phone="919999999999", role=UserRole.buyer)
    buyer_menu = service._main_menu(buyer_user)
    assert "Welcome back to Yaar!" in buyer_menu.body
    assert "Send your sourcing requirement" in buyer_menu.body
    assert [row.id for row in buyer_menu.rows] == ["buyer_start", "main_help", "main_feedback", "supplier_start"]
    assert [row.title for row in buyer_menu.rows] == ["New Sourcing Inquiry", "Help", "Feedback", "Switch to Supplier"]

    # Supplier role
    supplier_user = User(phone="919999999999", role=UserRole.supplier)
    supplier_menu = service._main_menu(supplier_user)
    assert "Welcome back to Yaar!" in supplier_menu.body
    assert "Type \"inbox\" to view active pending inquiries" in supplier_menu.body
    assert [row.id for row in supplier_menu.rows] == ["supplier_pending", "supplier_start", "main_help", "main_feedback", "buyer_start"]
    assert [row.title for row in supplier_menu.rows] == ["Inbox (Pending)", "Supplier Profile", "Help", "Feedback", "Switch to Buyer"]


def test_help_menu_has_about_feedback_and_back() -> None:
    service = WorkflowOrchestrator()
    user = User(phone="919999999999", role=UserRole.unknown)

    menu = service._help_menu(user)

    assert "Yaar help" in menu.body
    assert [row.title for row in menu.rows] == ["About Yaar", "Language", "Feedback", "Main Menu"]


def test_language_menu_supports_three_languages() -> None:
    service = WorkflowOrchestrator()

    menu = service._language_menu()

    assert [button.id for button in menu.buttons] == ["lang_en", "lang_hi", "lang_gu"]


def test_about_text_is_role_aware_without_setup_mode() -> None:
    service = WorkflowOrchestrator()
    buyer = User(phone="919999999999", role=UserRole.buyer)
    supplier = User(phone="918888888888", role=UserRole.supplier)

    assert "source industrial hardware" in service._about_text(buyer)
    assert "high-intent WhatsApp inquiries" in service._about_text(supplier)
    assert "receive structured" in service._about_text(supplier)


def test_interactive_fallback_uses_words_not_numbers() -> None:
    user = User(phone="919999999999", role=UserRole.unknown)

    fallback = _interactive_fallback_text(
        "Welcome",
        [],
        WorkflowOrchestrator()._main_menu(user).rows,
    )

    assert "Type buy for Buy / Source" in fallback
    assert "Type supply for Supply" in fallback
    assert "Type help for Help" in fallback
    assert "Reply 1" not in fallback


def test_set_role_preserves_both_side_user() -> None:
    service = WorkflowOrchestrator()
    user = User(phone="919999999999", role=UserRole.buyer)
    conversation = Conversation(user_id="user-1", current_state="registered", metadata_json={})

    service._set_role_value(user, UserRole.supplier)
    service._reset_conversation(conversation)

    assert user.role == UserRole.both


def test_supplier_inquiry_text_includes_code_and_quote_instruction() -> None:
    service = WorkflowOrchestrator()
    inquiry = Inquiry(
        id="inq-123456",
        buyer_id="buyer-1",
        raw_message="Need M8 x 40 SS bolts 500 pcs near Odhav",
        structured_json={"diameter": "M8", "length": "40mm", "material": "SS304", "quantity": 500, "location": "Odhav"},
        metadata_json={"short_code": "YQ-ABC123", "product_key": "bolts", "product_name": "Bolts"},
    )

    text = service._supplier_inquiry_text(inquiry)

    assert "Yaar Request YQ-ABC123" in text
    assert "Can you quote YQ-ABC123?" in text
    assert "Reply with price, stock, ETA, and MOQ." in text


def test_supplier_quick_reply_ids_are_detected() -> None:
    service = WorkflowOrchestrator()

    assert service._is_supplier_quick_reply("quote_yq-abc123") is True
    assert service._is_supplier_quick_reply("reject_yq-abc123") is True
    assert service._is_supplier_quick_reply("nostock_yq-abc123") is True
    assert service._is_supplier_quick_reply("hello") is False


def test_worker_enqueues_extra_text_and_interactive_messages(monkeypatch) -> None:
    enqueued = []

    class FakeQueue:
        def enqueue(self, *args):
            enqueued.append(args)

    monkeypatch.setattr(tasks, "outbound_queue", FakeQueue())
    workflow = WorkflowResult(
        handled=True,
        extra_outbound_messages=[
            OutboundMessage(to_phone="9191", body="Buyer summary"),
            OutboundMessage(
                to_phone="9282",
                body="Supplier inquiry",
                interaction=OutboundInteraction(
                    body="Supplier inquiry",
                    buttons=[ReplyButton(id="quote_YQ-ABC123", title="Quote")],
                ),
            ),
        ],
    )

    tasks._enqueue_extra_outbound_messages(workflow)

    assert enqueued[0][0] == "app.workers.tasks.send_buyer_message"
    assert enqueued[1][0] == "app.workers.tasks.send_interactive_message"


def test_confirmation_response_has_confirm_edit_cancel_buttons() -> None:
    service = WorkflowOrchestrator()
    conversation = Conversation(user_id="user-1", current_state="ready_to_route", metadata_json={})
    inquiry = Inquiry(
        id="inq-123456",
        buyer_id="buyer-1",
        raw_message="Need M8 x 40 SS bolts 500 pcs near Odhav",
        structured_json={"diameter": "M8", "length": "40mm", "material": "SS304", "quantity": 500, "location": "Odhav"},
        metadata_json={"short_code": "YQ-ABC123", "product_key": "bolts", "product_name": "Bolts"},
    )

    result = service._confirmation_response(conversation, inquiry)

    assert result.response_interaction is not None
    assert "Please confirm before I send this to suppliers." in result.response_interaction.body
    assert [button.title for button in result.response_interaction.buttons] == ["Confirm", "Edit", "Cancel"]


def test_out_of_scope_guard_blocks_non_hardware_requests() -> None:
    service = WorkflowOrchestrator()

    assert service._looks_like_out_of_scope_request("i want milk") is True
    assert service._looks_like_out_of_scope_request("need m8 bolts") is False


def test_location_distance_uses_50km_radius_inputs() -> None:
    service = WorkflowOrchestrator()

    near = service._distance_km((23.0225, 72.5714), (23.0300, 72.5800))
    far = service._distance_km((23.0225, 72.5714), (19.0760, 72.8777))

    assert near < 50
    assert far > 50


def test_out_of_scope_item_extraction() -> None:
    service = WorkflowOrchestrator()
    assert service._extract_out_of_scope_item("i want milk") == "milk"
    assert service._extract_out_of_scope_item("need tea") == "tea"
    assert service._extract_out_of_scope_item("looking for MCB") is None
    assert service._looks_like_out_of_scope_request("milk") is True
    assert service._looks_like_out_of_scope_request("i want milk") is True
    assert service._looks_like_out_of_scope_request("need food") is True


from unittest.mock import AsyncMock
import asyncio

def test_confirm_quote_selection_closed_check() -> None:
    service = WorkflowOrchestrator()
    session = AsyncMock()
    
    mock_inquiry = Inquiry(id="inq-12345", status=InquiryStatus.closed, metadata_json={"short_code": "YQ-ABC123"})
    mock_quote = Quote(id="quote-123", inquiry_id="inq-12345")
    
    session.get.side_effect = [mock_quote, mock_inquiry]
    
    user = User(phone="919999999999")
    result = asyncio.run(service._confirm_quote_selection(session, user, "confirm_quote_quote-123"))
    
    assert result.handled is True
    assert "no longer in review status" in result.response_text


def test_confirm_quote_selection_returns_mobile_number() -> None:
    from app.models.user import UserRole, User, Supplier
    
    service = WorkflowOrchestrator()
    session = AsyncMock()
    
    mock_inquiry = Inquiry(id="inq-123", status=InquiryStatus.buyer_reviewing, metadata_json={"short_code": "YQ-ABC123"})
    mock_quote = Quote(id="quote-123", inquiry_id="inq-123", supplier_id="sup-1", price=500, currency="Rs", unit="pc")
    
    mock_supplier_user = User(phone="919876543210")
    mock_supplier = Supplier(id="sup-1", user_id="user-1", shop_name="Test Shop")
    
    session.get.side_effect = [mock_quote, mock_inquiry, mock_supplier, mock_supplier_user]
    
    user = User(phone="919999999999")
    result = asyncio.run(service._confirm_quote_selection(session, user, "confirm_quote_quote-123"))
    
    assert result.handled is True
    assert "Mobile Number: 919876543210" in result.response_text
    assert "Test Shop" in result.response_text
    assert "An acceptance notification has been sent to the supplier" in result.response_text
    assert mock_inquiry.status == InquiryStatus.supplier_selected
    
    # Assert supplier acceptance message was enqueued
    assert len(result.extra_outbound_messages) == 1
    supplier_msg = result.extra_outbound_messages[0]
    assert supplier_msg.to_phone == "919876543210"
    assert "accepted by the buyer" in supplier_msg.body
    assert "Rs 500 per pc" in supplier_msg.body


def test_contact_quote_selection_returns_mobile_number() -> None:
    from app.models.user import UserRole, User, Supplier
    
    service = WorkflowOrchestrator()
    session = AsyncMock()
    
    mock_inquiry = Inquiry(id="inq-123", status=InquiryStatus.buyer_reviewing, metadata_json={"short_code": "YQ-ABC123"})
    mock_quote = Quote(id="quote-123", inquiry_id="inq-123", supplier_id="sup-1")
    
    mock_supplier_user = User(phone="919876543210")
    mock_supplier = Supplier(id="sup-1", user_id="user-1", shop_name="Test Shop")
    
    session.get.side_effect = [mock_quote, mock_inquiry, mock_supplier, mock_supplier_user]
    
    user = User(phone="919999999999")
    result = asyncio.run(service._confirm_quote_selection(session, user, "contact_quote_quote-123"))
    
    assert result.handled is True
    assert "Mobile Number: 919876543210" in result.response_text
    assert "Test Shop" in result.response_text
    assert "You can contact the supplier directly" in result.response_text
    # Contact option does NOT notify the supplier
    assert not result.extra_outbound_messages
    assert mock_inquiry.status == InquiryStatus.supplier_selected



def test_send_supplier_quote_options_returns_interaction() -> None:
    service = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(phone="919999999999")
    conversation = Conversation(user_id="user-1")
    inquiry = Inquiry(id="inq-123", metadata_json={"short_code": "YQ-ABC123"})
    
    result = asyncio.run(service._send_supplier_quote_options(session, user, conversation, inquiry))
    
    assert result.handled is True
    assert result.response_interaction is not None
    assert "Select a quick response option" in result.response_interaction.body
    assert [row.title for row in result.response_interaction.rows] == [
        "We Have (Ready Stock)",
        "We Have (ETA 1-2 Days)",
        "We Have (ETA 3-5 Days)",
        "No Stock",
        "Reject / Pass",
        "Custom Text Quote"
    ]


def test_supplier_onboarding_flow_with_categories() -> None:
    from unittest.mock import AsyncMock
    import asyncio
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    from app.models.user import User, Supplier
    from app.models.conversation import Conversation

    service = WorkflowOrchestrator()
    session = AsyncMock()

    user = User(phone="919999999999")
    supplier = Supplier(id="sup-1", user_id="user-1")
    service._ensure_supplier = AsyncMock(return_value=supplier)

    # 1. State: location -> transitions to categories
    conversation = Conversation(user_id="user-1", current_state="supplier_onboarding_location")
    message = {"location": {"latitude": 23.0, "longitude": 72.0}}
    result = asyncio.run(service._handle_supplier_onboarding(session, user, conversation, message))

    assert conversation.current_state == "supplier_onboarding_categories"
    assert "categories of hardware and tools" in result.response_interaction.body
    assert "1. Fasteners" in result.response_interaction.body
    assert "5. Raw Materials" in result.response_interaction.body

    # 2. State: categories invalid input -> stays on categories
    conversation = Conversation(user_id="user-1", current_state="supplier_onboarding_categories")
    message = {"body_text": "invalid input"}
    result = asyncio.run(service._handle_supplier_onboarding(session, user, conversation, message))

    assert conversation.current_state == "supplier_onboarding_categories"
    assert "categories you supply" in result.response_interaction.body

    # 3. State: categories valid input -> resets conversation & registers
    conversation = Conversation(user_id="user-1", current_state="supplier_onboarding_categories")
    message = {"body_text": "1, 3"}
    result = asyncio.run(service._handle_supplier_onboarding(session, user, conversation, message))

    assert conversation.current_state == "registered"
    assert supplier.categories == ["fasteners", "tools"]
    assert "registration received" in result.response_text



