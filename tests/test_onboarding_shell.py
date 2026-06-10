from app.models.user import User, UserRole
from app.models.conversation import Conversation
from app.models.inquiry import Inquiry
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
