from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

from app.models.user import User, UserRole
from app.models.conversation import Conversation
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.quote import Quote
from app.schemas.interaction import OutboundInteraction, ReplyButton
from app.services.workflow_orchestrator import OutboundMessage, WorkflowOrchestrator, WorkflowResult
from app.workers import tasks
from app.workers.tasks import _interactive_fallback_text
from app.core.config import settings


def test_main_menu_has_production_options() -> None:
    service = WorkflowOrchestrator()
    user = User(phone="919999999999", role=UserRole.unknown)

    menu = service._main_menu(user)

    assert "Welcome to Yaar" in menu.body
    assert menu.buttons is None
    assert [row.id for row in menu.rows] == ["buyer_start", "main_help", "main_feedback"]
    assert [row.title for row in menu.rows] == ["Start an Inquiry", "Help", "Feedback"]


def test_environment_command_reports_current_environment(monkeypatch) -> None:
    service = WorkflowOrchestrator()
    monkeypatch.setattr(settings, "app_env", "staging")

    result = service._environment_status()

    assert result.handled is True
    assert result.response_text == "Current environment: staging"


def test_main_menu_role_aware() -> None:
    service = WorkflowOrchestrator()
    
    # Buyer role
    buyer_user = User(phone="919999999999", role=UserRole.buyer)
    buyer_menu = service._main_menu(buyer_user)
    assert "*Welcome back*" in buyer_menu.body
    assert "Send what you need in one message" in buyer_menu.body
    assert [row.id for row in buyer_menu.rows] == [
        "buyer_start",
        "buyer_reorder",
        "buyer_inquiries",
        "main_help",
        "main_feedback",
    ]
    assert [row.title for row in buyer_menu.rows] == [
        "New Sourcing Inquiry",
        "Order Again",
        "My Inquiries",
        "Help",
        "Feedback",
    ]

    # Supplier role
    supplier_user = User(phone="919999999999", role=UserRole.supplier)
    supplier_menu = service._main_menu(supplier_user)
    assert "*Supplier inbox*" in supplier_menu.body
    assert "Review matched requests" in supplier_menu.body
    assert [row.id for row in supplier_menu.rows] == ["supplier_pending", "supplier_start", "supplier_status", "main_help", "main_feedback"]
    assert [row.title for row in supplier_menu.rows] == ["Inbox (Pending)", "Profile Details", "Account Status", "Help", "Feedback"]


def test_registered_buyer_start_does_not_restart_profile_onboarding() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import asyncio
    from app.models.user import Buyer

    service = WorkflowOrchestrator()
    session = AsyncMock()
    session.add = MagicMock()
    user = User(id="user-1", phone="919999999999", name="Krishn", role=UserRole.buyer, is_active=True)
    buyer = Buyer(
        id="buyer-1",
        user_id=user.id,
        location="Ahmedabad",
        metadata_json={"gps": {"latitude": 23.02, "longitude": 72.57}},
    )
    conversation = Conversation(
        user_id=user.id,
        current_state="registered",
        active_inquiry_id="old-inquiry",
        metadata_json={"temporary": True},
    )
    result_proxy = MagicMock()
    result_proxy.scalar_one_or_none.return_value = buyer
    session.execute.return_value = result_proxy

    result = asyncio.run(service._register_buyer(session, user, conversation))

    assert conversation.current_state == "registered"
    assert conversation.active_inquiry_id is None
    assert conversation.metadata_json == {}
    assert user.display_name == "Krishn"
    assert buyer.location == "Ahmedabad"
    assert "*Start a sourcing request*" in result.response_text
    assert "set up your buyer profile" not in result.response_text
    session.add.assert_not_called()


def test_inactive_supplier_receives_no_whatsapp_response() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import asyncio

    service = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(
        id="user-paused",
        phone="919777777777",
        role=UserRole.supplier,
        is_active=False,
    )
    conversation = Conversation(
        user_id=user.id,
        current_state="registered",
        metadata_json={},
    )
    service._get_or_create_user = AsyncMock(return_value=user)
    service._get_or_create_conversation = AsyncMock(return_value=conversation)
    service._privacy_consent_required = MagicMock(return_value=False)

    result = asyncio.run(
        service.handle_inbound_message(
            session,
            {"from_phone": user.phone, "body_text": "hi", "message_type": "text"},
        )
    )

    assert result.handled is True
    assert result.response_text is None
    assert result.response_interaction is None


def test_greeting_recovers_buyer_from_stale_onboarding_state() -> None:
    from unittest.mock import AsyncMock
    import asyncio

    service = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(
        id="user-1",
        phone="919999999999",
        name="Krishn",
        role=UserRole.buyer,
        is_active=True,
    )
    conversation = Conversation(
        user_id=user.id,
        current_state="buyer_onboarding_name",
        active_inquiry_id="old-inquiry",
        metadata_json={"temporary": True},
    )
    service._get_or_create_user = AsyncMock(return_value=user)
    service._get_or_create_conversation = AsyncMock(return_value=conversation)
    service._privacy_consent_required = MagicMock(return_value=False)

    result = asyncio.run(
        service.handle_inbound_message(
            session,
            {"from_phone": user.phone, "body_text": "hi", "message_type": "text"},
        )
    )

    assert conversation.current_state == "registered"
    assert conversation.active_inquiry_id is None
    assert conversation.metadata_json == {}
    assert user.display_name == "Krishn"
    assert result.response_interaction is not None
    assert "*Welcome back*" in result.response_interaction.body


def test_buyer_start_does_not_require_profile_location() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import asyncio
    from app.models.user import Buyer

    service = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(id="user-1", phone="919999999999", name="Krishn", role=UserRole.buyer)
    buyer = Buyer(id="buyer-1", user_id=user.id, location=None)
    conversation = Conversation(user_id=user.id, current_state="registered", metadata_json={})
    result_proxy = MagicMock()
    result_proxy.scalar_one_or_none.return_value = buyer
    session.execute.return_value = result_proxy

    result = asyncio.run(service._register_buyer(session, user, conversation))

    assert conversation.current_state == "registered"
    assert result.response_location_request is None
    assert "*Start a sourcing request*" in result.response_text


def test_legacy_both_role_is_locked_to_supplier_workspace() -> None:
    from unittest.mock import AsyncMock
    import asyncio

    service = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(id="user-1", phone="919999999999", name="Krishn", role=UserRole.both)
    conversation = Conversation(user_id=user.id, current_state="registered", metadata_json={})

    result = asyncio.run(service._register_buyer(session, user, conversation))

    assert conversation.current_state == "registered"
    assert "supplier workspace" in result.response_text
    assert [row.id for row in service._main_menu(user).rows][:2] == ["supplier_pending", "supplier_start"]


def test_help_menu_has_about_feedback_and_back() -> None:
    service = WorkflowOrchestrator()
    user = User(phone="919999999999", role=UserRole.unknown)

    menu = service._help_menu(user)

    assert "Yaar help" in menu.body
    assert [row.title for row in menu.rows] == ["About Yaar", "Feedback", "Main Menu"]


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

    assert "Type buy for Start an Inquiry" in fallback
    assert "Type supply" not in fallback
    assert "Type help for Help" in fallback
    assert "Reply 1" not in fallback


def test_new_user_receives_privacy_link_and_consent_gate() -> None:
    from unittest.mock import AsyncMock
    import asyncio

    service = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(id="user-1", phone="919999999999", role=UserRole.unknown, is_active=True)
    conversation = Conversation(user_id=user.id, current_state="registered", metadata_json={})
    service._get_or_create_user = AsyncMock(return_value=user)
    service._get_or_create_conversation = AsyncMock(return_value=conversation)

    result = asyncio.run(
        service.handle_inbound_message(
            session,
            {"from_phone": user.phone, "body_text": "hi", "message_type": "text"},
        )
    )

    assert user.role == UserRole.unknown
    assert result.extra_outbound_messages is not None
    policy_interaction = result.extra_outbound_messages[0].interaction
    assert policy_interaction is not None
    assert policy_interaction.cta_url == "https://www.yaar.buzz/privacy-policy"
    assert policy_interaction.cta_label == "View Privacy Policy"
    assert result.response_interaction is not None
    assert [button.id for button in result.response_interaction.buttons] == [
        "privacy_agree",
        "privacy_not_now",
    ]


def test_privacy_agreement_is_persisted_and_audited() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import asyncio

    service = WorkflowOrchestrator()
    session = AsyncMock()
    session.add = MagicMock()
    user = User(id="user-1", phone="919999999999", role=UserRole.unknown)
    conversation = Conversation(user_id=user.id, current_state="registered", metadata_json={})
    service._get_or_create_user = AsyncMock(return_value=user)
    service._get_or_create_conversation = AsyncMock(return_value=conversation)

    result = asyncio.run(
        service.handle_inbound_message(
            session,
            {
                "from_phone": user.phone,
                "body_text": "Agree & Continue",
                "interactive_id": "privacy_agree",
                "message_type": "interactive",
                "provider_message_id": "wamid.consent-1",
            },
        )
    )

    assert user.privacy_consent_at is not None
    assert user.privacy_policy_version == "2026-07-28"
    assert user.privacy_consent_source == "whatsapp_registration"
    audit = session.add.call_args.args[0]
    assert audit.event_name == "privacy_policy_accepted"
    assert audit.metadata_json["provider_message_id"] == "wamid.consent-1"
    assert result.response_interaction is not None
    assert "Privacy choices saved" in result.response_interaction.body


def test_unconsented_media_is_not_sent_to_ocr() -> None:
    from unittest.mock import AsyncMock
    import asyncio

    service = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(id="user-1", phone="919999999999", role=UserRole.unknown)
    conversation = Conversation(user_id=user.id, current_state="registered", metadata_json={})
    service._get_or_create_user = AsyncMock(return_value=user)
    service._get_or_create_conversation = AsyncMock(return_value=conversation)
    service._process_image_ocr = AsyncMock(return_value="M8 bolt")

    result = asyncio.run(
        service.handle_inbound_message(
            session,
            {
                "from_phone": user.phone,
                "message_type": "image",
                "media": {"type": "image", "id": "media-1"},
            },
        )
    )

    service._process_image_ocr.assert_not_awaited()
    assert result.response_interaction is not None
    assert result.response_interaction.buttons[0].id == "privacy_agree"


def test_worker_enqueues_native_cta_url_message(monkeypatch) -> None:
    enqueued = []

    class FakeQueue:
        def enqueue(self, *args):
            enqueued.append(args)

    monkeypatch.setattr(tasks, "outbound_queue", FakeQueue())
    workflow = WorkflowResult(
        handled=True,
        extra_outbound_messages=[
            OutboundMessage(
                to_phone="9191",
                body="Review privacy",
                interaction=OutboundInteraction(
                    body="Review privacy",
                    cta_url="https://www.yaar.buzz/privacy-policy",
                    cta_label="View Privacy Policy",
                ),
            )
        ],
    )

    tasks._enqueue_extra_outbound_messages(workflow)

    assert enqueued[0] == (
        "app.workers.tasks.send_cta_url_message",
        "9191",
        "Review privacy",
        "View Privacy Policy",
        "https://www.yaar.buzz/privacy-policy",
    )


def test_set_role_value_ignores_when_already_set() -> None:
    service = WorkflowOrchestrator()
    user = User(phone="919999999999", role=UserRole.buyer)
    conversation = Conversation(user_id="user-1", current_state="registered", metadata_json={})

    service._set_role_value(user, UserRole.supplier)
    service._reset_conversation(conversation)

    assert user.role == UserRole.buyer


def test_supplier_inquiry_text_includes_code_and_quote_instruction() -> None:
    service = WorkflowOrchestrator()
    inquiry = Inquiry(
        id="inq-123456",
        buyer_id="buyer-1",
        raw_message="Need M8 x 40 SS bolts 500 pcs near Odhav",
        structured_json={
            "grade": "10.9",
            "finish": "Zinc",
            "length": "40mm",
            "diameter": "M8",
            "material": "SS304",
            "quantity": 500,
            "standard": "ISO",
            "head_type": "Countersunk",
            "thread_type": "Full Thread",
            "location": "Odhav",
            "delivery_location": "Vatva GIDC",
            "latitude": 22.9559652,
            "longitude": 72.6592701,
        },
        location="Odhav",
        metadata_json={"short_code": "YQ-ABC123", "product_key": "bolts", "product_name": "Bolts"},
    )

    text = service._supplier_inquiry_text(inquiry)

    assert "*New matched request · YQ-ABC123*" in text
    assert "Can you supply this?" in text
    assert "Reply with price" not in text
    assert "*Grade:* 10.9" in text
    assert "*Finish:* Zinc" in text
    assert "*Standard:* ISO" in text
    assert "*Head Type:* Countersunk" in text
    assert "*Thread Type:* Full Thread" in text
    assert "Location:" not in text
    assert "Odhav" not in text
    assert "Vatva GIDC" not in text
    assert "22.9559652" not in text
    assert "72.6592701" not in text
    assert inquiry.structured_json["location"] == "Odhav"
    assert inquiry.location == "Odhav"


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
    assert "*Review request · YQ-ABC123*" in result.response_interaction.body
    assert "Is everything correct?" in result.response_interaction.body
    assert [row.title for row in result.response_interaction.rows] == [
        "Send to Suppliers",
        "Edit Requirement",
        "Cancel",
    ]


def test_out_of_scope_guard_blocks_non_hardware_requests() -> None:
    service = WorkflowOrchestrator()

    assert service._looks_like_out_of_scope_request("i want milk") is True
    assert service._looks_like_out_of_scope_request("i need towl") is True
    assert service._looks_like_out_of_scope_request("need towel") is True
    assert service._looks_like_out_of_scope_request("need m8 bolts") is False


def test_location_distance_uses_50km_radius_inputs() -> None:
    service = WorkflowOrchestrator()

    near = service._distance_km((23.0225, 72.5714), (23.0300, 72.5800))
    far = service._distance_km((23.0225, 72.5714), (19.0760, 72.8777))

    assert near < 50
    assert far > 50


def test_mobile_urgent_value_uses_urgent_inquiry_timeout() -> None:
    service = WorkflowOrchestrator()
    urgent_before = datetime.now(UTC)
    urgent_expiry = service._expiry_for("urgent")
    urgent_after = datetime.now(UTC)
    normal_before = datetime.now(UTC)
    normal_expiry = service._expiry_for("normal")
    normal_after = datetime.now(UTC)

    urgent_delta = timedelta(minutes=settings.urgent_inquiry_timeout_minutes)
    normal_delta = timedelta(minutes=settings.normal_inquiry_timeout_minutes)
    assert urgent_before + urgent_delta <= urgent_expiry <= urgent_after + urgent_delta
    assert normal_before + normal_delta <= normal_expiry <= normal_after + normal_delta


from unittest.mock import AsyncMock
import asyncio

def test_confirm_quote_selection_closed_check() -> None:
    from app.models.user import Buyer

    service = WorkflowOrchestrator()
    session = AsyncMock()
    
    mock_inquiry = Inquiry(id="inq-12345", buyer_id="buyer-1", status=InquiryStatus.closed, metadata_json={"short_code": "YQ-ABC123"})
    mock_quote = Quote(id="quote-123", inquiry_id="inq-12345")
    session.get.side_effect = [mock_quote, mock_inquiry]
    buyer_result = MagicMock()
    buyer_result.scalar_one_or_none.return_value = Buyer(id="buyer-1", user_id="user-1")
    session.execute.return_value = buyer_result

    user = User(id="user-1", phone="919999999999")
    result = asyncio.run(service._confirm_quote_selection(session, user, "confirm_quote_quote-123"))
    
    assert result.handled is True
    assert "*Quote can’t be accepted" in result.response_text


def test_confirm_quote_selection_returns_mobile_number() -> None:
    from app.models.user import Buyer, User, Supplier
    
    service = WorkflowOrchestrator()
    session = AsyncMock()
    
    mock_inquiry = Inquiry(id="inq-123", buyer_id="buyer-1", status=InquiryStatus.buyer_reviewing, metadata_json={"short_code": "YQ-ABC123"})
    mock_quote = Quote(id="quote-123", inquiry_id="inq-123", supplier_id="sup-1", price=500, currency="Rs", unit="pc")
    
    mock_supplier_user = User(phone="919876543210")
    mock_supplier = Supplier(id="sup-1", user_id="user-1", shop_name="Test Shop")
    
    session.get.side_effect = [mock_quote, mock_inquiry, mock_supplier, mock_supplier_user]
    buyer_result = MagicMock()
    buyer_result.scalar_one_or_none.return_value = Buyer(id="buyer-1", user_id="user-1")
    session.execute.return_value = buyer_result

    user = User(id="user-1", phone="919999999999")
    result = asyncio.run(service._confirm_quote_selection(session, user, "confirm_quote_quote-123"))
    
    assert result.handled is True
    assert "*Mobile:* 919876543210" in result.response_text
    assert "Test Shop" in result.response_text
    assert "The supplier has been notified" in result.response_text
    assert mock_inquiry.status == InquiryStatus.supplier_selected
    assert mock_inquiry.metadata_json["selected_quote_id"] == "quote-123"
    assert mock_inquiry.metadata_json["selected_supplier_id"] == "sup-1"
    assert mock_inquiry.metadata_json["confirmed_quote_id"] == "quote-123"
    assert mock_inquiry.metadata_json["confirmed_supplier_id"] == "sup-1"
    assert mock_inquiry.metadata_json["confirmed_channel"] == "whatsapp"
    assert mock_inquiry.metadata_json["confirmed_supplier_phone"] == "919876543210"
    
    # Assert supplier acceptance message was enqueued
    assert len(result.extra_outbound_messages) == 1
    supplier_msg = result.extra_outbound_messages[0]
    assert supplier_msg.to_phone == "919876543210"
    assert "*Your quote was accepted · YQ-ABC123*" in supplier_msg.body
    assert "*Buyer mobile:* 919999999999" in supplier_msg.body
    assert "Rs 500 per pc" in supplier_msg.body


def test_confirm_quote_selection_is_idempotent_for_same_quote() -> None:
    from app.models.user import Buyer, User, Supplier
    
    service = WorkflowOrchestrator()
    session = AsyncMock()
    
    mock_inquiry = Inquiry(
        id="inq-123",
        buyer_id="buyer-1",
        status=InquiryStatus.supplier_selected,
        metadata_json={
            "short_code": "YQ-ABC123",
            "selected_quote_id": "quote-123",
            "confirmed_quote_id": "quote-123",
        },
    )
    mock_quote = Quote(id="quote-123", inquiry_id="inq-123", supplier_id="sup-1", price=500, currency="Rs", unit="pc")
    mock_supplier_user = User(phone="919876543210")
    mock_supplier = Supplier(id="sup-1", user_id="supplier-user-1", shop_name="Test Shop")
    
    session.get.side_effect = [mock_quote, mock_inquiry, mock_supplier, mock_supplier_user]
    buyer_result = MagicMock()
    buyer_result.scalar_one_or_none.return_value = Buyer(id="buyer-1", user_id="user-1")
    session.execute.return_value = buyer_result

    user = User(id="user-1", phone="919999999999")
    result = asyncio.run(service._confirm_quote_selection(session, user, "confirm_quote_quote-123"))
    
    assert result.handled is True
    assert "already confirmed" in result.response_text
    assert result.extra_outbound_messages is None
    assert mock_inquiry.status == InquiryStatus.supplier_selected


def test_contact_quote_selection_returns_mobile_number() -> None:
    from app.models.user import Buyer, User, Supplier
    
    service = WorkflowOrchestrator()
    session = AsyncMock()
    
    mock_inquiry = Inquiry(id="inq-123", buyer_id="buyer-1", status=InquiryStatus.buyer_reviewing, metadata_json={"short_code": "YQ-ABC123"})
    mock_quote = Quote(id="quote-123", inquiry_id="inq-123", supplier_id="sup-1")
    
    mock_supplier_user = User(phone="919876543210")
    mock_supplier = Supplier(id="sup-1", user_id="user-1", shop_name="Test Shop")
    
    session.get.side_effect = [mock_quote, mock_inquiry, mock_supplier, mock_supplier_user]
    buyer_result = MagicMock()
    buyer_result.scalar_one_or_none.return_value = Buyer(id="buyer-1", user_id="user-1")
    session.execute.return_value = buyer_result

    user = User(id="user-1", phone="919999999999")
    result = asyncio.run(service._confirm_quote_selection(session, user, "contact_quote_quote-123"))
    
    assert result.handled is True
    assert "shared only after you accept a quote" in result.response_text
    assert "919876543210" not in result.response_text
    assert mock_inquiry.status == InquiryStatus.buyer_reviewing


def test_contact_quote_selection_quotes_ready_status() -> None:
    from app.models.user import Buyer, User, Supplier
    
    service = WorkflowOrchestrator()
    session = AsyncMock()
    
    mock_inquiry = Inquiry(id="inq-123", buyer_id="buyer-1", status=InquiryStatus.quotes_ready, metadata_json={"short_code": "YQ-ABC123"})
    mock_quote = Quote(id="quote-123", inquiry_id="inq-123", supplier_id="sup-1")
    
    mock_supplier_user = User(phone="919876543210")
    mock_supplier = Supplier(id="sup-1", user_id="user-1", shop_name="Test Shop")
    
    session.get.side_effect = [mock_quote, mock_inquiry, mock_supplier, mock_supplier_user]
    buyer_result = MagicMock()
    buyer_result.scalar_one_or_none.return_value = Buyer(id="buyer-1", user_id="user-1")
    session.execute.return_value = buyer_result

    user = User(id="user-1", phone="919999999999")
    result = asyncio.run(service._confirm_quote_selection(session, user, "contact_quote_quote-123"))
    
    assert result.handled is True
    assert "shared only after you accept a quote" in result.response_text
    assert "919876543210" not in result.response_text
    assert mock_inquiry.status == InquiryStatus.quotes_ready




def test_send_supplier_quote_options_returns_interaction() -> None:
    service = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(phone="919999999999")
    conversation = Conversation(user_id="user-1")
    inquiry = Inquiry(
        id="inq-123",
        status=InquiryStatus.waiting_for_quotes,
        metadata_json={"short_code": "YQ-ABC123"},
    )
    
    result = asyncio.run(service._send_supplier_quote_options(session, user, conversation, inquiry))
    
    assert result.handled is True
    assert result.response_interaction is not None
    assert "Step 1 of 3" in result.response_interaction.body
    assert "Choose current availability" in result.response_interaction.body
    assert [row.title for row in result.response_interaction.rows] == [
        "Ready Stock",
        "Available in 1-2 Days",
        "Available in 3-5 Days",
        "No Stock",
        "Pass",
        "Write Full Quote"
    ]


def test_send_quote_button_opens_guided_supplier_flow() -> None:
    from app.models.supplier_delivery import InquirySupplierRoute
    from app.models.user import Supplier

    service = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(id="user-1", phone="919999999999", role=UserRole.supplier)
    supplier = Supplier(id="supplier-1", user_id=user.id)
    route = InquirySupplierRoute(
        id="route-1",
        inquiry_id="inquiry-1",
        supplier_id=supplier.id,
        status="sent",
        metadata_json={"short_code": "YQ-ABC123"},
    )
    inquiry = Inquiry(
        id="inquiry-1",
        status=InquiryStatus.waiting_for_quotes,
        metadata_json={"short_code": "YQ-ABC123"},
    )
    conversation = Conversation(user_id=user.id)
    expected = WorkflowResult(handled=True, response_text="guided")
    service._ensure_supplier = AsyncMock(return_value=supplier)
    service._find_supplier_route_for_reply = AsyncMock(return_value=route)
    service._send_supplier_quote_options = AsyncMock(return_value=expected)
    session.get.return_value = inquiry

    result = asyncio.run(
        service._handle_supplier_reply(
            session,
            user,
            conversation,
            {
                "body_text": "quote_YQ-ABC123",
                "interactive_id": "quote_YQ-ABC123",
                "interactive_title": "Send Quote",
            },
        )
    )

    assert result is expected
    service._send_supplier_quote_options.assert_awaited_once_with(
        session,
        user,
        conversation,
        inquiry,
    )


def test_buyer_review_does_not_offer_free_form_detail() -> None:
    service = WorkflowOrchestrator()
    conversation = Conversation(user_id="user-1")
    inquiry = Inquiry(
        id="inquiry-1",
        status=InquiryStatus.ready_to_route,
        structured_json={"diameter": "M8", "quantity": 50},
        metadata_json={"short_code": "YQ-ABC123", "product_name": "Bolts"},
    )

    result = service._confirmation_response(conversation, inquiry)

    assert result.response_interaction is not None
    assert [row.id for row in result.response_interaction.rows] == [
        "confirm_inquiry",
        "edit_inquiry",
        "cancel_inquiry",
    ]
    assert "label: value" not in result.response_interaction.body.lower()


def test_stale_supplier_onboarding_is_closed_without_profile_mutation() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import asyncio

    service = WorkflowOrchestrator()
    session = AsyncMock()
    session.add = MagicMock()
    user = User(id="user-1", phone="919999999999", role=UserRole.unknown, is_active=True)
    conversation = Conversation(
        user_id="user-1",
        current_state="supplier_onboarding_categories",
        active_inquiry_id="old-inquiry",
        metadata_json={"draft": True},
    )
    service._get_or_create_user = AsyncMock(return_value=user)
    service._get_or_create_conversation = AsyncMock(return_value=conversation)
    service._privacy_consent_required = MagicMock(return_value=False)

    result = asyncio.run(
        service.handle_inbound_message(
            session,
            {"from_phone": user.phone, "body_text": "1, 3", "message_type": "text"},
        )
    )

    assert conversation.current_state == "registered"
    assert conversation.active_inquiry_id is None
    assert conversation.metadata_json == {}
    assert "Self-registration is not available" in result.response_text
    session.add.assert_not_called()


def test_buyer_inquiry_does_not_pause_for_profile_onboarding() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import asyncio
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    from app.models.user import User, Buyer, UserRole
    from app.models.conversation import Conversation
    from app.models.inquiry import Inquiry, InquiryStatus

    service = WorkflowOrchestrator()
    session = AsyncMock()

    mock_res = MagicMock()
    mock_res.scalars.return_value.all.return_value = []
    mock_res.scalar_one_or_none.return_value = None
    async def mock_execute(stmt, *args, **kwargs):
        return mock_res
    session.execute.side_effect = mock_execute

    user = User(phone="919999999999", name="Krishn", role=UserRole.buyer, language="en")
    buyer = Buyer(id="buyer-1", user_id="user-1", location="Odhav")
    service._ensure_buyer = AsyncMock(return_value=buyer)

    # Start a new inquiry without profile name/location onboarding.
    conversation = Conversation(user_id="user-1", current_state="registered")
    message = {"body_text": "Need M8 x 40 SS bolts 500 pcs"}
    
    result = asyncio.run(service._handle_buyer_inquiry(session, user, conversation, message))

    assert conversation.current_state not in {"buyer_onboarding_location", "buyer_onboarding_name"}
    assert "pending_inquiry_body" not in (conversation.metadata_json or {})
    assert not result.response_text or "What name should Yaar use" not in result.response_text
    return

    # 2. Simulate providing GPS location
    inquiry = Inquiry(
        id="inq-123",
        buyer_id="buyer-1",
        raw_message="Need M8 x 40 SS bolts 500 pcs",
        structured_json={"diameter": "M8", "length": "40mm", "material": "SS304", "quantity": 500},
        metadata_json={"short_code": "YQ-12345", "product_key": "bolts", "product_name": "Bolts"},
    )
    session.get.return_value = inquiry
    location_msg = {"location": {"latitude": 23.0225, "longitude": 72.5714}}
    original_metadata = conversation.metadata_json
    from app.agentic.spec_templates import ProductSpecCatalog, ProductTemplate, SpecField
    service.inquiry_extractor._get_catalog = AsyncMock(
        return_value=ProductSpecCatalog.from_templates(
            [
                ProductTemplate(
                    category_key="fasteners",
                    product_key="bolts",
                    label="Bolts",
                    required_fields=["diameter", "length", "material", "quantity"],
                    fields=[
                        SpecField(key="diameter", label="Diameter", question="What diameter?"),
                        SpecField(key="length", label="Length", question="What length?"),
                        SpecField(key="material", label="Material", question="What material?"),
                        SpecField(key="quantity", label="Quantity", question="How many pieces?"),
                    ],
                )
            ]
        )
    )
    
    result = asyncio.run(service._apply_missing_spec_answer(
        session, user, buyer, conversation, inquiry, "", location_msg
    ))

    assert conversation.metadata_json.get("awaiting_inquiry_location") is None
    assert conversation.metadata_json is not original_metadata
    assert inquiry.location == "23.0225,72.5714"
    assert inquiry.structured_json["location"] == "23.0225,72.5714"
    
    # Since no other specs are missing, it should proceed to confirmation/feedback
    assert conversation.current_state in {InquiryStatus.ready_to_route.value, InquiryStatus.missing_specs.value}

    # 3. Simulate skip location
    buyer.location = "Odhav"
    conversation.metadata_json = {"awaiting_inquiry_location": True, "product_key": "bolts"}
    inquiry.location = None
    inquiry.structured_json = {"diameter": "M8", "length": "40mm", "material": "SS304", "quantity": 500}
    
    result = asyncio.run(service._apply_missing_spec_answer(
        session, user, buyer, conversation, inquiry, "skip", {}
    ))
    
    assert conversation.metadata_json.get("awaiting_inquiry_location") is None
    assert inquiry.location == "Odhav" # fallbacks to profile location

    # 4. Simulate text location name
    conversation.metadata_json = {"awaiting_inquiry_location": True, "product_key": "bolts"}
    inquiry.location = None
    inquiry.structured_json = {"diameter": "M8", "length": "40mm", "material": "SS304", "quantity": 500}
    
    result = asyncio.run(service._apply_missing_spec_answer(
        session, user, buyer, conversation, inquiry, "Sanand", {}
    ))
    
    assert conversation.metadata_json.get("awaiting_inquiry_location") is None
    assert inquiry.location == "Sanand"


def test_location_step_recovers_legacy_inquiry_without_product_key() -> None:
    from unittest.mock import AsyncMock

    from app.agentic.spec_templates import ProductSpecCatalog, ProductTemplate, SpecField
    from app.models.conversation import Conversation
    from app.models.inquiry import Inquiry, InquiryStatus
    from app.models.user import Buyer, User
    from app.services.workflow_orchestrator import WorkflowOrchestrator

    service = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(phone="919999999999", language="en")
    buyer = Buyer(id="buyer-1", user_id="user-1", location="Odhav")
    conversation = Conversation(
        user_id="user-1",
        current_state=InquiryStatus.missing_specs.value,
        metadata_json={"awaiting_inquiry_location": True},
    )
    inquiry = Inquiry(
        id="inq-legacy",
        buyer_id="buyer-1",
        raw_message="Bearing",
        structured_json={},
        metadata_json={"product_key": None, "product_name": None},
        status=InquiryStatus.missing_specs,
    )
    bearing = ProductTemplate(
        category_key="bearings",
        product_key="bearings",
        label="Bearings",
        aliases=["bearing", "bearings"],
        required_fields=["type", "bearing_number", "quantity"],
        fields=[
            SpecField(key="type", label="Bearing type", question="Which bearing type?"),
            SpecField(
                key="bearing_number",
                label="Bearing number",
                question="What bearing number?",
            ),
            SpecField(key="quantity", label="Quantity", question="How many pieces?"),
        ],
    )
    service.inquiry_extractor._get_catalog = AsyncMock(
        return_value=ProductSpecCatalog.from_templates([bearing])
    )

    result = asyncio.run(
        service._apply_missing_spec_answer(
            session,
            user,
            buyer,
            conversation,
            inquiry,
            "skip",
            {},
        )
    )

    assert inquiry.metadata_json["product_key"] is None
    assert conversation.metadata_json["awaiting_inquiry_location"] is True
    assert "Share your current location" in result.response_location_request


def test_unknown_user_sends_new_inquiry_auto_registers() -> None:
    from unittest.mock import AsyncMock, MagicMock
    import asyncio
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    from app.models.user import User, Buyer, UserRole
    from app.models.conversation import Conversation
    from app.models.inquiry import InquiryStatus
    from app.agentic.router_agent import MessageRouterAgent, RouterAgentOutput, MessageIntent

    service = WorkflowOrchestrator()
    session = AsyncMock()

    mock_res = MagicMock()
    mock_res.scalars.return_value.all.return_value = []
    mock_res.scalar_one_or_none.return_value = None
    async def mock_execute(stmt, *args, **kwargs):
        return mock_res
    session.execute.side_effect = mock_execute

    user = User(
        phone="919999999999",
        role=UserRole.unknown,
        language="en",
        is_active=True,
        privacy_consent_at=datetime.now(UTC),
        privacy_policy_version="2026-07-28",
        privacy_consent_source="whatsapp_registration",
    )
    buyer = Buyer(id="buyer-1", user_id="user-1")
    
    # Mock database lookup for buyer profile, user, and conversation to return mock objects
    session.execute.side_effect = None
    async def mock_execute_buyer(stmt, *args, **kwargs):
        from app.models.user import Buyer, User
        from app.models.conversation import Conversation
        stmt_str = str(stmt)
        if "users" in stmt_str:
            mock_user_res = MagicMock()
            mock_user_res.scalar_one_or_none.return_value = user
            return mock_user_res
        if "buyers" in stmt_str:
            mock_buyer_res = MagicMock()
            mock_buyer_res.scalar_one_or_none.return_value = buyer
            return mock_buyer_res
        if "conversation" in stmt_str:
            mock_conv_res = MagicMock()
            mock_conv_res.scalar_one_or_none.return_value = conversation
            return mock_conv_res
        return mock_res
    session.execute.side_effect = mock_execute_buyer

    session.add = MagicMock()
    session.flush = AsyncMock()
    session.commit = AsyncMock()

    service.router.classify = AsyncMock(return_value=RouterAgentOutput(
        intent=MessageIntent.new_inquiry, confidence=0.9, reason="User needs bolts"
    ))

    conversation = Conversation(user_id="user-1", current_state="registered")
    message = {"from_phone": "919999999999", "body_text": "i need bolts"}

    result = asyncio.run(service.handle_inbound_message(session, message))

    # Assert user role updated
    assert user.role == UserRole.buyer
    # Assert conversation status updated
    assert conversation.current_state != "buyer_onboarding_name"
    assert "pending_inquiry_body" not in (conversation.metadata_json or {})
    assert not result.response_text or "What name should Yaar use for you?" not in result.response_text
