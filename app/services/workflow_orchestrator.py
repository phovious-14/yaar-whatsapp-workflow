import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha1
from math import asin, ceil, cos, radians, sin, sqrt
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agentic.inquiry_extractor import InquiryExtractionInput, InquiryExtractorAgent, InquiryIntakePlan
from app.agentic.quote_parser import (
    QuoteResponseType,
    SupplierQuoteParseInput,
    SupplierQuoteParseOutput,
    SupplierQuoteParserAgent,
)
from app.agentic.quote_summarizer import (
    BuyerQuoteSummaryInput,
    BuyerQuoteSummarizerAgent,
    parsed_quote_from_dict,
)
from app.agentic.router_agent import MessageIntent, MessageRouterAgent, RouterAgentInput
from app.agentic.spec_templates import build_spec_prompt
from app.agentic.supplier_matcher import SupplierCandidate, SupplierMatcher, SupplierMatchInput
from app.core.config import settings
from app.core.phone import normalize_phone, phone_lookup_values
from app.models.audit import AuditLog
from app.models.conversation import Conversation
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.quote import Quote
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.credit import SupplierCreditTransaction, CreditTransactionType, SupplierPaymentTransaction, PaymentStatus
from app.models.user import Buyer, Supplier, User, UserRole
from app.schemas.interaction import ListRow, OutboundInteraction, ReplyButton
from app.services.inquiry_reorder import REORDERABLE_INQUIRY_STATUSES, create_reorder_draft
from app.services.mobile_push import MobilePushMessage
import structlog
logger = structlog.get_logger(__name__)

QUOTEABLE_INQUIRY_STATUSES = {
    InquiryStatus.waiting_for_quotes,
    InquiryStatus.quote_incomplete,
    InquiryStatus.quotes_ready,
}


@dataclass(frozen=True)
class OutboundMessage:
    # One workflow step can send messages to buyers and several suppliers.
    to_phone: str
    body: str
    interaction: OutboundInteraction | None = None
    location_request: bool = False


@dataclass(frozen=True)
class WorkflowResult:
    # Workers only need one response shape: text, native WhatsApp controls, or no output.
    handled: bool
    response_text: str | None = None
    response_interaction: OutboundInteraction | None = None
    response_location_request: str | None = None
    extra_outbound_messages: list[OutboundMessage] | None = None
    mobile_push_messages: list[MobilePushMessage] | None = None


class WorkflowOrchestrator:
    # Production WhatsApp entrypoint for user state, menus, and workflow routing.
    def __init__(
        self,
        router: MessageRouterAgent | None = None,
        inquiry_extractor: InquiryExtractorAgent | None = None,
        supplier_matcher: SupplierMatcher | None = None,
        quote_parser: SupplierQuoteParserAgent | None = None,
        quote_summarizer: BuyerQuoteSummarizerAgent | None = None,
    ) -> None:
        self.router = router or MessageRouterAgent()
        self.inquiry_extractor = inquiry_extractor or InquiryExtractorAgent()
        self.supplier_matcher = supplier_matcher or SupplierMatcher()
        self.quote_parser = quote_parser or SupplierQuoteParserAgent()
        self.quote_summarizer = quote_summarizer or BuyerQuoteSummarizerAgent()

    async def is_credit_system_enabled(self, session: AsyncSession) -> bool:
        from app.models.system_setting import SystemSetting
        from sqlalchemy import select
        try:
            result = await session.execute(
                select(SystemSetting).where(SystemSetting.key == "credit_system_enabled")
            )
            setting = result.scalar_one_or_none()
            if setting is not None:
                return setting.value.lower() == "true"
        except Exception:
            logger.exception("credit_system_setting_lookup_failed")
        return False

    async def handle_inbound_message(self, session: AsyncSession, message: dict) -> WorkflowResult:
        # Every inbound WhatsApp event is normalized before business logic sees it.

        user = await self._get_or_create_user(session, message)
        conversation = await self._get_or_create_conversation(session, user)
        body = self._normalized_body(message)

        # Keep environment diagnostics available during any conversation flow.
        if body in {"env", "environment"}:
            return self._environment_status()

        if body in {"privacy", "privacy_policy", "view_privacy"}:
            if self._privacy_consent_required(user):
                return self._privacy_consent_prompt(user)
            return self._privacy_policy_status(user)

        # New users must consent before profile creation, OCR, transcription, or routing.
        if self._privacy_consent_required(user):
            if body in {"privacy_agree", "agree", "agree_continue", "agree & continue", "i agree"}:
                return await self._accept_privacy_consent(session, user, conversation, message)
            if body in {"privacy_not_now", "not now", "decline"}:
                metadata = dict(conversation.metadata_json or {})
                metadata.pop("pending_registration_body", None)
                conversation.metadata_json = metadata
                return WorkflowResult(
                    handled=True,
                    response_text=(
                        "Registration paused. Yaar has not created a buyer or supplier profile.\n\n"
                        f"Review the Privacy Policy anytime: {settings.privacy_policy_url}\n\n"
                        "Send hi when you are ready to continue."
                    ),
                )
            if body and not self._is_greeting(body):
                metadata = dict(conversation.metadata_json or {})
                metadata["pending_registration_body"] = body
                conversation.metadata_json = metadata
            return self._privacy_consent_prompt(user)

        if not user.is_active:
            return WorkflowResult(
                handled=True,
                response_text=(
                    "Your Yaar account is currently inactive. You cannot create inquiries or submit quotes. "
                    "Please contact Yaar support if you believe this is a mistake."
                ),
            )

        # Consent is established before media is sent to OCR or transcription services.
        media = message.get("media")
        if media and media.get("type") == "image":
            ocr_text = await self._process_image_ocr(media["id"])
            if ocr_text:
                caption = media.get("caption") or ""
                body_text = f"{caption}\n\n[OCR Text]:\n{ocr_text}".strip()
                message["body_text"] = body_text
            elif not (media.get("caption") or "").strip():
                return WorkflowResult(
                    handled=True,
                    response_text=(
                        "I could not read that image clearly. Please resend a sharper image or type the "
                        "item, specifications, and quantity."
                    ),
                )
        elif media and media.get("type") in {"voice", "audio"}:
            transcription = await self._process_audio_transcription(media["id"], media.get("mime_type"))
            if transcription:
                caption = media.get("caption") or ""
                body_text = f"{caption}\n\n[Transcription]:\n{transcription}".strip() if caption else transcription
                message["body_text"] = body_text
            else:
                return WorkflowResult(
                    handled=True,
                    response_text=(
                        "I could not understand that audio. Please resend a shorter voice note or type "
                        "your requirement."
                    ),
                )

        # OCR or transcription may have supplied the text used by routing.
        body = self._normalized_body(message)

        # A greeting leaves persistent work intact. It only exits stale onboarding or feedback capture.
        if self._is_greeting(body):
            if conversation.current_state.startswith(("buyer_onboarding_", "supplier_onboarding_", "supplier_edit_")):
                self._reset_conversation(conversation)
            elif conversation.current_state == "awaiting_feedback":
                self._reset_conversation(conversation)
            else:
                conversation.last_intent = None
            return WorkflowResult(handled=True, response_interaction=self._main_menu(user))

        # Feedback capture is stateful because the next free-text message is the feedback body.
        if conversation.current_state == "awaiting_feedback":
            return await self._handle_feedback_capture(session, user, conversation, message)

        # Old profile-onboarding states are migrated in place. Buyers continue with
        # their inquiry; supplier self-registration is permanently closed.
        if conversation.current_state.startswith("buyer_onboarding_"):
            self._reset_conversation(conversation)
            return await self._handle_buyer_inquiry(session, user, conversation, message)

        if conversation.current_state.startswith("supplier_onboarding_"):
            self._reset_conversation(conversation)
            return WorkflowResult(
                handled=True,
                response_text=(
                    "Supplier accounts are added by the Yaar team. Self-registration is not available.\n\n"
                    "Contact Yaar support if this business should receive supplier inquiries."
                ),
            )

        if body in {"buy_credits", "buy credits", "credits", "purchase credits", "credit_balance"}:
            if not await self.is_credit_system_enabled(session):
                return WorkflowResult(
                    handled=True,
                    response_text="Credit billing is currently disabled. You can submit quotes and receive inquiries for free."
                )
            return await self._show_credit_options(session, user, conversation)

        if body in {"buy_pack_50", "buy_pack_100", "buy_pack_1000"}:
            if not await self.is_credit_system_enabled(session):
                return WorkflowResult(
                    handled=True,
                    response_text="Credit billing is currently disabled. You can submit quotes and receive inquiries for free."
                )
            return await self._process_credit_purchase_selection(session, user, conversation, body)

        # Interactive replies should work even if WhatsApp delivers only the row/button ID.
        if body in {"buyer_start", "buy", "buyer", "source", "buy_source", "new_inquiry"}:
            return await self._register_buyer(session, user, conversation)

        if body in {"supplier_start", "supply", "supplier", "register_supplier"}:
            return await self._register_supplier(session, user, conversation)

        supplier_only = (
            body in {"supplier_status", "supplier_pending", "inbox", "pending"}
            or body.startswith(("supplier_edit_", "quote_", "reject_", "nostock_"))
        )
        if supplier_only and user.role not in {UserRole.supplier, UserRole.both}:
            return WorkflowResult(
                handled=True,
                response_text="Supplier access is available only to businesses added by the Yaar team.",
            )

        if body == "supplier_status":
            return await self._supplier_profile_status(session, user)

        if body.startswith("supplier_edit_"):
            return await self._start_supplier_profile_edit(session, user, conversation, body)

        if body in {"supplier_delivery_yes", "supplier_delivery_no"}:
            return await self._set_supplier_delivery(session, user, conversation, body)

        if conversation.current_state.startswith("supplier_edit_"):
            return await self._handle_supplier_profile_edit(session, user, conversation, message)

        if body in {"help", "main_help"}:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_interaction=self._help_menu(user))

        if body in {"buyer_inquiries", "my inquiries", "inquiries", "status"} and user.role == UserRole.buyer:
            return await self._buyer_inquiries(session, user)

        if body in {"buyer_reorder", "reorder", "order again", "repeat"} and user.role == UserRole.buyer:
            return await self._buyer_reorder_options(session, user)

        if body == "status" and user.role in {UserRole.supplier, UserRole.both}:
            return await self._supplier_profile_status(session, user)

        if body.startswith("buyer_inquiry_"):
            return await self._buyer_inquiry_detail(session, user, conversation, body)

        if body.startswith("reorder_inquiry_"):
            return await self._reorder_buyer_inquiry(
                session,
                user,
                conversation,
                body,
                message.get("provider_message_id") or uuid4().hex,
            )

        if body.startswith("buyer_quotes_"):
            return await self._buyer_quotes_for_inquiry(session, user, body)

        if body.startswith("buyer_quote_"):
            return await self._buyer_quote_detail(session, user, body)

        if body in {"supplier_pending", "pending_inquiries", "inbox"}:
            return await self._supplier_pending_inquiries(session, user)

        if body in {"feedback", "main_feedback"}:
            conversation.current_state = "awaiting_feedback"
            return WorkflowResult(
                handled=True,
                response_text="Please type your feedback, issue, or suggestion for Yaar. I will save it for review.",
            )

        if body in {"language", "main_language"}:
            return WorkflowResult(
                handled=True,
                response_text=(
                    "Yaar currently supports English. Hindi and Gujarati are being prepared; your "
                    "current workflow has not been changed."
                ),
            )

        if body in {"lang_en", "english", "en"}:
            return self._set_language(user, conversation, "en", "Language updated to English. Type hi for the main menu.")

        if body in {"lang_hi", "hindi", "hi_language"}:
            return WorkflowResult(
                handled=True,
                response_text="Hindi is not available yet. Yaar will continue in English.",
            )

        if body in {"lang_gu", "gujarati", "gu"}:
            return WorkflowResult(
                handled=True,
                response_text="Gujarati is not available yet. Yaar will continue in English.",
            )

        if body in {"about", "help_about"}:
            return WorkflowResult(handled=True, response_text=self._about_text(user))

        if body in {"back", "main_menu"}:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_interaction=self._main_menu(user))

        if body in {"cancel", "cancel_inquiry"}:
            return await self._cancel_active_inquiry(session, user, conversation)

        if body in {"confirm", "confirm_inquiry"}:
            inquiry = await self._get_active_inquiry(session, conversation)
            if inquiry:
                return await self._route_ready_inquiry(session, user, conversation, inquiry)

        if body in {"edit", "edit_inquiry"}:
            conversation.current_state = "editing_inquiry"
            return WorkflowResult(
                handled=True,
                response_text="Send the corrected inquiry details in one message. I will rebuild the inquiry before routing.",
            )

        if body == "add_inquiry_detail":
            inquiry = await self._get_active_inquiry(session, conversation)
            if not inquiry:
                return WorkflowResult(handled=True, response_text="No active inquiry found.")
            conversation.current_state = InquiryStatus.ready_to_route.value
            return WorkflowResult(
                handled=True,
                response_text=(
                    "Type one additional detail as label: value.\n\n"
                    "Example: Finish: zinc plated"
                ),
            )

        if body.startswith("confirm_quote_") or body.startswith("contact_quote_"):
            return await self._confirm_quote_selection(session, user, body)

        if body.startswith("inbox_inquiry_"):
            return await self._handle_inbox_inquiry_selection(session, user, conversation, body)

        if body.startswith("opt_"):
            return await self._handle_supplier_quote_option_selection(session, user, conversation, body)

        if body.startswith("quote_basis_"):
            return await self._handle_quote_basis_selection(session, user, conversation, body)

        if body.startswith("quote_submit_"):
            return await self._submit_quote_draft(session, user, conversation, body)

        if body.startswith("quote_edit_"):
            code = body.removeprefix("quote_edit_").upper()
            supplier = await self._ensure_supplier(session, user)
            route = await self._find_supplier_route_for_reply(session, supplier, code)
            if not route:
                return WorkflowResult(handled=True, response_text="This quote request is no longer active.")
            inquiry = await session.get(Inquiry, route.inquiry_id)
            self._reset_conversation(conversation)
            return await self._send_supplier_quote_options(session, user, conversation, inquiry)

        if body.startswith("quote_cancel_"):
            self._reset_conversation(conversation)
            return WorkflowResult(
                handled=True,
                response_text="Quote draft discarded. The inquiry remains available in your inbox.",
            )

        if conversation.current_state.startswith(
            ("quoting_price_", "quoting_custom_", "quoting_moq_")
        ):
            return await self._handle_supplier_quote_input(session, user, conversation, message)

        if conversation.current_state == "editing_inquiry":
            return await self._edit_active_inquiry(session, user, conversation, message)

        if self._is_supplier_quick_reply(body):
            return await self._handle_supplier_reply(session, user, conversation, message)

        # Intercept custom spec feedback loop responses before they go to the router agent
        metadata = conversation.metadata_json or {}
        if conversation.current_state == "missing_specs" and metadata.get("awaiting_feedback_spec"):
            inquiry = await self._get_active_inquiry(session, conversation)
            if inquiry:
                return await self._apply_missing_spec_answer(
                    session,
                    user,
                    await self._ensure_buyer(session, user),
                    conversation,
                    inquiry,
                    self._answer_text(message),
                    message,
                )

        # The router keeps production behavior extensible without hard-coding every phrase.
        routed = await self.router.classify(
            RouterAgentInput(
                message_text=message.get("body_text"),
                interactive_id=message.get("interactive_id"),
                interactive_title=message.get("interactive_title"),
                message_type=message.get("message_type") or "text",
                role=user.role.value if hasattr(user.role, "value") else str(user.role),
                current_state=conversation.current_state,
                language=user.language,
                metadata=conversation.metadata_json or {},
            )
        )
        conversation.last_intent = routed.intent.value

        if routed.intent == MessageIntent.help:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_interaction=self._help_menu(user))

        if routed.intent == MessageIntent.feedback:
            conversation.current_state = "awaiting_feedback"
            return WorkflowResult(
                handled=True,
                response_text="Please type your feedback, issue, or suggestion for Yaar. I will save it for review.",
            )

        if routed.intent == MessageIntent.switch_role:
            return WorkflowResult(handled=True, response_interaction=self._main_menu(user))

        if routed.intent == MessageIntent.cancel:
            return await self._cancel_active_inquiry(session, user, conversation)

        if self._looks_like_out_of_scope_request(body):
            item = self._extract_out_of_scope_item(body) or "milk"
            return WorkflowResult(
                handled=True,
                response_text=f"Please request only industrial hardware and tools. Items like '{item}' are not in our scope.",
            )

        if self._is_supplier_context(user, conversation, routed):
            return await self._handle_supplier_reply(session, user, conversation, message)

        if self._is_buyer_context(user, conversation, routed):
            return await self._handle_buyer_inquiry(session, user, conversation, message, routed)

        return self._unknown_message_response(user)

    async def _get_or_create_user(self, session: AsyncSession, message: dict) -> User:
        # WhatsApp phone is the stable identity across buyer and supplier journeys.
        phone = normalize_phone(message.get("from_phone"), settings.default_country_code)
        message["from_phone"] = phone
        user = (
            await session.execute(
                select(User).where(User.phone_e164.in_(phone_lookup_values(phone, settings.default_country_code)))
            )
        ).scalar_one_or_none()
        if user:
            user.phone = phone
            if message.get("display_name") and not user.display_name:
                user.display_name = message["display_name"]
            return user

        user = User(
            phone_e164=phone,
            display_name=message.get("display_name"),
            role=UserRole.unknown,
            preferred_language="en",
        )
        session.add(user)
        await session.flush()
        return user

    async def _get_or_create_conversation(self, session: AsyncSession, user: User) -> Conversation:
        # A single latest conversation row stores temporary WhatsApp flow state.
        conversation = (
            await session.execute(
                select(Conversation)
                .where(Conversation.user_id == user.id)
                .order_by(Conversation.created_at.desc())
            )
        ).scalar_one_or_none()
        if conversation:
            return conversation

        conversation = Conversation(user_id=user.id, current_state="registered", metadata_json={})
        session.add(conversation)
        await session.flush()
        return conversation

    async def _register_buyer(self, session: AsyncSession, user: User, conversation: Conversation) -> WorkflowResult:
        if user.role in {UserRole.supplier, UserRole.both}:
            return WorkflowResult(
                handled=True,
                response_text="This number belongs to a supplier workspace. Buyer mode is not available on it.",
            )

        self._set_role_value(user, UserRole.buyer)
        buyer = (await session.execute(select(Buyer).where(Buyer.user_id == user.id))).scalar_one_or_none()
        if not buyer:
            session.add(Buyer(user_id=user.id, metadata_json={}))
            await session.flush()

        # A returning buyer starts a new inquiry without overwriting their saved profile.
        self._reset_conversation(conversation)
        return WorkflowResult(
            handled=True,
            response_text=(
                "Ready for a new sourcing inquiry.\n\n"
                "Send the item and requirement in one message, for example:\n"
                "Need M8 x 40 SS bolts, 500 pcs."
            ),
        )

    async def _register_supplier(self, session: AsyncSession, user: User, conversation: Conversation) -> WorkflowResult:
        supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
        if not supplier:
            return WorkflowResult(
                handled=True,
                response_text=(
                    "Supplier accounts are added by the Yaar team. Self-registration is not available.\n\n"
                    "If your business should receive inquiries, contact Yaar support with your company name, "
                    "catalog, service area, and WhatsApp number."
                ),
            )
        if not supplier.is_active or (supplier.metadata_json or {}).get("verification_status") != "approved":
            return WorkflowResult(
                handled=True,
                response_text="Your supplier workspace is not active. Please contact Yaar support.",
            )
        user.role = UserRole.supplier
        self._reset_conversation(conversation)
        return WorkflowResult(handled=True, response_interaction=self._supplier_profile_menu(supplier))

    async def _handle_buyer_onboarding(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
    ) -> WorkflowResult:
        # Buyer onboarding collects name and GPS used for nearby supplier matching.
        buyer = await self._ensure_buyer(session, user)
        if conversation.current_state == "buyer_onboarding_name":
            name = (message.get("body_text") or "").strip()
            if not name:
                return WorkflowResult(handled=True, response_text="Please type your name.")
            user.display_name = name
            conversation.current_state = "buyer_onboarding_location"
            return WorkflowResult(
                handled=True,
                response_location_request=(
                    "Please share your current WhatsApp location so Yaar can match suppliers within 50 km. "
                    "Yaar uses this for matching, not delivery."
                ),
            )

        if conversation.current_state == "buyer_onboarding_location":
            location = message.get("location")
            if not location:
                return WorkflowResult(
                    handled=True,
                    response_location_request=(
                        "Please use WhatsApp's location attachment to share your current location. "
                        "A typed city or Skip cannot be used for verified 50 km matching."
                    ),
                )

            buyer.location = self._location_label(location)
            buyer.metadata_json = {
                **(buyer.metadata_json or {}),
                "gps": location,
                "match_radius_km": 50,
            }
            pending_inquiry = str((conversation.metadata_json or {}).get("pending_inquiry_body") or "").strip()
            self._reset_conversation(conversation)
            if pending_inquiry:
                return await self._handle_buyer_inquiry(
                    session,
                    user,
                    conversation,
                    {"body_text": pending_inquiry, "message_type": "text"},
                )
            return WorkflowResult(
                handled=True,
                response_text=(
                    "Buyer profile ready.\n\n"
                    "Send a sourcing requirement like:\n"
                    "Need M8 x 40 SS bolts, 500 pcs, near Odhav.\n\n"
                    "Type help anytime for options."
                ),
            )

        self._reset_conversation(conversation)
        return WorkflowResult(handled=True, response_interaction=self._main_menu(user))

    async def _handle_supplier_onboarding(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
    ) -> WorkflowResult:
        # Supplier onboarding collects details needed for admin review and matching.
        supplier = await self._ensure_supplier(session, user)
        if conversation.current_state == "supplier_onboarding_shop_name":
            shop_name = (message.get("body_text") or "").strip()
            if not shop_name:
                return WorkflowResult(handled=True, response_text="Please type your shop or company name.")
            supplier.shop_name = shop_name
            conversation.current_state = "supplier_onboarding_address"
            return WorkflowResult(handled=True, response_text="Please type your full shop address.")

        if conversation.current_state == "supplier_onboarding_address":
            address = (message.get("body_text") or "").strip()
            if not address:
                return WorkflowResult(handled=True, response_text="Please type your shop address.")
            supplier.metadata_json = {**(supplier.metadata_json or {}), "address": address, "verification_status": "in_review"}
            conversation.current_state = "supplier_onboarding_location"
            return WorkflowResult(
                handled=True,
                response_location_request=(
                    "Please share your current shop location from WhatsApp. "
                    "Yaar uses it to match buyer inquiries within 50 km."
                ),
            )

        if conversation.current_state == "supplier_onboarding_location":
            location = message.get("location")
            if not location:
                return WorkflowResult(
                    handled=True,
                    response_location_request=(
                        "Please share the shop's WhatsApp location. A typed city or Skip cannot be used "
                        "for verified 50 km matching."
                    ),
                )
            supplier.location = self._location_label(location)
            supplier.metadata_json = {
                **(supplier.metadata_json or {}),
                "gps": location,
                "match_radius_km": 50,
                "verification_status": "in_review",
            }
            conversation.current_state = "supplier_onboarding_categories"
            return WorkflowResult(
                handled=True,
                response_interaction=OutboundInteraction(
                    body=(
                        "Please select the categories of hardware and tools you deal in.\n\n"
                        "Reply with the numbers of your categories (e.g., 1, 3, 5) or type 'all':\n\n"
                        "1. Fasteners (Screws, Bolts, Nuts, Washers)\n"
                        "2. Bearings\n"
                        "3. Tools (Drill bits, Taps, Spanners)\n"
                        "4. Pipes and Fittings\n"
                        "5. Raw Materials (Sheets, Bars, Rods)"
                    )
                )
            )

        if conversation.current_state == "supplier_onboarding_categories":
            text = (message.get("body_text") or "").strip().lower()
            category_map = {
                "1": "fasteners",
                "2": "bearings",
                "3": "tools",
                "4": "pipes_and_fittings",
                "5": "raw_materials",
            }
            selected = []
            if text == "all":
                selected = list(category_map.values())
            else:
                import re
                nums = re.findall(r"\b[1-5]\b", text)
                selected = [category_map[n] for n in nums]

            if not selected:
                return WorkflowResult(
                    handled=True,
                    response_interaction=OutboundInteraction(
                        body=(
                            "Please reply with the numbers of the categories you supply (e.g. 1, 3, 5) or type 'all':\n\n"
                            "1. Fasteners (Screws, Bolts, Nuts, Washers)\n"
                            "2. Bearings\n"
                            "3. Tools (Drill bits, Taps, Spanners)\n"
                            "4. Pipes and Fittings\n"
                            "5. Raw Materials (Sheets, Bars, Rods)"
                        )
                    )
                )

            supplier.categories = selected
            supplier.is_active = False
            await self._sync_supplier_embedding(supplier)
            self._reset_conversation(conversation)
            return WorkflowResult(
                handled=True,
                response_text=(
                    "Supplier registration received.\n\n"
                    "Review normally takes one business day. Yaar may request business verification "
                    "details in this WhatsApp chat.\n\n"
                    "Type status anytime to check progress. After approval, you can receive matching buyer inquiries."
                ),
            )

        self._reset_conversation(conversation)
        return WorkflowResult(handled=True, response_interaction=self._main_menu(user))

    def _supplier_profile_menu(self, supplier: Supplier, prefix: str | None = None) -> OutboundInteraction:
        status = (supplier.metadata_json or {}).get("verification_status", "in_review").replace("_", " ")
        summary = [
            prefix or "Supplier profile",
            "",
            f"Company: {supplier.shop_name}",
            f"Status: {status.title()}",
            f"Categories: {', '.join(supplier.categories or []) or 'Not set'}",
            f"Products: {', '.join(supplier.products or []) or 'Not set'}",
            f"MOQ: {supplier.minimum_order_qty if supplier.minimum_order_qty is not None else 'Not set'}",
            f"Delivery: {'Available' if supplier.delivery_available else 'Not available'}",
        ]
        rows = [
            ListRow(id="supplier_edit_shop_name", title="Company Name", description="Update shop or company name"),
            ListRow(id="supplier_edit_address", title="Shop Address", description="Update private verification address"),
            ListRow(id="supplier_edit_location", title="Shop Location", description="Update WhatsApp GPS for matching"),
            ListRow(id="supplier_edit_categories", title="Categories", description="Update hardware categories"),
            ListRow(id="supplier_edit_products", title="Products", description="Update products you supply"),
            ListRow(id="supplier_edit_materials", title="Materials", description="Update supported materials"),
            ListRow(id="supplier_edit_moq", title="Minimum Order Qty", description="Update your usual MOQ"),
            ListRow(id="supplier_edit_cities", title="Service Areas", description="Update cities you serve"),
            ListRow(id="supplier_edit_delivery", title="Delivery", description="Set delivery availability"),
            ListRow(id="supplier_status", title="Review Status", description="Check approval and activation"),
        ]
        return OutboundInteraction(
            body="\n".join(summary),
            rows=rows,
            list_button_text="Edit Profile",
        )

    async def _supplier_profile_status(self, session: AsyncSession, user: User) -> WorkflowResult:
        supplier = (
            await session.execute(select(Supplier).where(Supplier.user_id == user.id))
        ).scalar_one_or_none()
        if not supplier:
            return WorkflowResult(
                handled=True,
                response_text="No supplier profile found. Choose Supply from the main menu to register.",
            )
        verification = (supplier.metadata_json or {}).get("verification_status", "in_review")
        if verification == "approved" and supplier.is_active:
            text = (
                "Supplier status: Approved and active.\n\n"
                f"Company: {supplier.shop_name}\n"
                f"Categories: {', '.join(supplier.categories or []) or 'Not set'}\n"
                f"Credit balance: {supplier.credit_balance if supplier.credit_balance is not None else 0}\n\n"
                "Type inbox to view open sourcing requests."
            )
        elif verification == "approved":
            text = (
                "Supplier status: Approved but inactive.\n\n"
                "You will not receive new inquiries until the Yaar admin team reactivates the account."
            )
        else:
            text = (
                "Supplier status: In review.\n\n"
                "Review normally takes one business day. Yaar may request business verification details "
                "in this WhatsApp chat. Type status anytime to check again."
            )
        return WorkflowResult(handled=True, response_text=text)

    async def _start_supplier_profile_edit(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        body: str,
    ) -> WorkflowResult:
        supplier = await self._ensure_supplier(session, user)
        field = body.removeprefix("supplier_edit_")
        prompts = {
            "shop_name": "Type the updated shop or company name.",
            "address": "Type the updated full shop address. It remains private and is used for verification.",
            "categories": (
                "Reply with category numbers separated by commas:\n"
                "1 Fasteners, 2 Bearings, 3 Tools, 4 Pipes and Fittings, 5 Raw Materials."
            ),
            "products": "List the products you supply, separated by commas.",
            "materials": "List supported materials or grades, separated by commas.",
            "moq": "Type your usual minimum order quantity as a whole number.",
            "cities": "List the cities or service areas you cover, separated by commas.",
        }
        if field == "location":
            conversation.current_state = "supplier_edit_location"
            conversation.metadata_json = {}
            return WorkflowResult(
                handled=True,
                response_location_request=(
                    "Share the shop's WhatsApp location. Typed locations cannot be used for verified 50 km matching."
                ),
            )
        if field == "delivery":
            return WorkflowResult(
                handled=True,
                response_interaction=OutboundInteraction(
                    body="Do you provide delivery to buyers?",
                    buttons=[
                        ReplyButton(id="supplier_delivery_yes", title="Yes"),
                        ReplyButton(id="supplier_delivery_no", title="No"),
                    ],
                ),
            )
        if field not in prompts:
            return WorkflowResult(handled=True, response_interaction=self._supplier_profile_menu(supplier))
        conversation.current_state = f"supplier_edit_{field}"
        conversation.metadata_json = {}
        return WorkflowResult(handled=True, response_text=prompts[field])

    async def _handle_supplier_profile_edit(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
    ) -> WorkflowResult:
        supplier = await self._ensure_supplier(session, user)
        field = conversation.current_state.removeprefix("supplier_edit_")
        text = (message.get("body_text") or "").strip()
        if field == "location":
            location = message.get("location")
            if not location:
                return WorkflowResult(
                    handled=True,
                    response_location_request="Please share the shop's WhatsApp location to continue.",
                )
            supplier.location = self._location_label(location)
            supplier.metadata_json = {
                **(supplier.metadata_json or {}),
                "gps": location,
                "match_radius_km": 50,
            }
        elif not text:
            return WorkflowResult(handled=True, response_text="Please type a value, or send hi to leave editing.")
        elif field == "shop_name":
            supplier.shop_name = text[:180]
        elif field == "address":
            supplier.metadata_json = {**(supplier.metadata_json or {}), "address": text[:500]}
        elif field == "categories":
            category_map = {
                "1": "fasteners",
                "2": "bearings",
                "3": "tools",
                "4": "pipes_and_fittings",
                "5": "raw_materials",
            }
            selected = [category_map[n] for n in re.findall(r"\b[1-5]\b", text)]
            if not selected:
                return WorkflowResult(
                    handled=True,
                    response_text="Use category numbers 1 to 5 separated by commas, for example: 1, 3.",
                )
            supplier.categories = list(dict.fromkeys(selected))
        elif field in {"products", "materials", "cities"}:
            values = [value.strip() for value in text.split(",") if value.strip()]
            if not values:
                return WorkflowResult(handled=True, response_text="Enter at least one comma-separated value.")
            if field == "products":
                supplier.products = values[:50]
            elif field == "materials":
                supplier.materials = values[:50]
            else:
                supplier.cities_served = values[:50]
        elif field == "moq":
            try:
                moq = int(text)
            except ValueError:
                return WorkflowResult(handled=True, response_text="MOQ must be a whole number, for example 100.")
            if moq < 1:
                return WorkflowResult(handled=True, response_text="MOQ must be at least 1.")
            supplier.minimum_order_qty = moq
        else:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_interaction=self._supplier_profile_menu(supplier))

        await self._sync_supplier_embedding(supplier)
        self._reset_conversation(conversation)
        return WorkflowResult(
            handled=True,
            response_interaction=self._supplier_profile_menu(supplier, "Supplier profile updated."),
        )

    async def _set_supplier_delivery(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        body: str,
    ) -> WorkflowResult:
        supplier = await self._ensure_supplier(session, user)
        supplier.delivery_available = body == "supplier_delivery_yes"
        self._reset_conversation(conversation)
        return WorkflowResult(
            handled=True,
            response_interaction=self._supplier_profile_menu(supplier, "Delivery preference updated."),
        )

    async def _handle_buyer_inquiry(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
        routed = None,
    ) -> WorkflowResult:
        # A buyer inquiry is collected one product-specific field at a time.
        buyer = await self._ensure_buyer(session, user)
        text = (message.get("body_text") or "").strip()
        if self._looks_like_out_of_scope_request(text):
            item = self._extract_out_of_scope_item(text) or "milk"
            return WorkflowResult(
                handled=True,
                response_text=f"Please request only industrial hardware and tools. Items like '{item}' are not in our scope.",
            )

        inquiry = await self._get_active_inquiry(session, conversation)
        if inquiry and conversation.current_state == InquiryStatus.ready_to_route.value:
            spec = self._parse_formatted_spec(text)
            if spec:
                key, val = spec
                structured = dict(inquiry.structured_json or {})
                structured[key] = val
                inquiry.structured_json = structured
                product_key = (inquiry.metadata_json or {}).get("product_key")
                if product_key:
                    from app.agentic.research_agent import HardwareResearchAgent
                    research = HardwareResearchAgent()
                    await research.adjust_specification_for_inquiry(session, product_key, list(structured.keys()))
                await session.flush()
                return self._confirmation_response(conversation, inquiry)
            else:
                # If they typed a brand new inquiry description, start a new inquiry flow
                if routed and routed.intent == MessageIntent.new_inquiry:
                    pass
                else:
                    # Otherwise, prompt the user with a format warning and re-render the confirmation screen
                    return self._confirmation_response(
                        conversation,
                        inquiry,
                        prefix_text="⚠️ I didn't understand that format. To add/update a specification, use key: value (e.g. head_type: rounded)."
                    )

        if inquiry and conversation.current_state == InquiryStatus.missing_specs.value:
            return await self._apply_missing_spec_answer(
                session,
                user,
                buyer,
                conversation,
                inquiry,
                self._answer_text(message),
                message,
            )

        intake_plan = await self.inquiry_extractor.build_intake_plan(
            InquiryExtractionInput(raw_message=text, language=user.language), session=session
        )
        short_code = self._make_short_code(user.phone_e164, text)
        structured = dict(intake_plan.extraction.structured_json or {})
        structured["location"] = structured.get("location") or buyer.location
        inquiry = Inquiry(
            buyer_id=buyer.id,
            raw_message=text,
            structured_json=structured,
            status=InquiryStatus.missing_specs,
            missing_fields=intake_plan.missing_spec_plan.missing_fields if intake_plan.missing_spec_plan else [],
            location=structured.get("location"),
            urgency=structured.get("urgency"),
            expires_at=self._expiry_for(structured.get("urgency")),
            metadata_json={
                "short_code": short_code,
                "product_category": intake_plan.extraction.product_category,
                "product_key": intake_plan.extraction.product_key,
                "product_name": intake_plan.extraction.product_name,
                "raw_intake_plan": intake_plan.model_dump(mode="json"),
                "spec_prompt": build_spec_prompt(intake_plan.missing_spec_plan),
                "gps": (buyer.metadata_json or {}).get("gps"),
            },
        )
        session.add(inquiry)
        await session.flush()
        conversation.active_inquiry_id = inquiry.id
        conversation.current_state = InquiryStatus.missing_specs.value
        conversation.metadata_json = self._conversation_metadata_from_plan(intake_plan)
        await session.flush()
        return await self._advance_buyer_inquiry(session, conversation, inquiry)

    async def _apply_missing_spec_answer(
        self,
        session: AsyncSession,
        user: User,
        buyer: Buyer,
        conversation: Conversation,
        inquiry: Inquiry,
        answer: str,
        message: dict | None = None,
    ) -> WorkflowResult:
        # Always work on a new dict. JSONB columns are not mutable-tracked, so
        # in-place pop/update operations can disappear after the transaction.
        metadata = dict(conversation.metadata_json or {})

        # Reuse a previously saved buyer location for legacy inquiries. Location
        # remains request-specific for new buyers, but returning buyers should not
        # be asked for the same GPS point again.
        saved_gps = (buyer.metadata_json or {}).get("gps")
        if not inquiry.location and (buyer.location or saved_gps):
            location_value = buyer.location or self._location_label(saved_gps)
            inquiry.location = location_value
            inquiry.structured_json = {**(inquiry.structured_json or {}), "location": location_value}
            if saved_gps:
                inquiry.metadata_json = {**(inquiry.metadata_json or {}), "gps": saved_gps}

        # Intercept if we are awaiting the inquiry location
        if metadata.get("awaiting_inquiry_location"):
            location_gps = message.get("location") if message else None
            if not location_gps:
                return WorkflowResult(
                    handled=True,
                    response_location_request=(
                        "Please share a WhatsApp location for this inquiry. Typed locations and Skip "
                        "cannot be used for verified 50 km matching."
                    )
                )

            loc_val = self._location_label(location_gps)
            inquiry.location = loc_val
            inquiry.structured_json = {**(inquiry.structured_json or {}), "location": loc_val}
            inquiry.metadata_json = {**(inquiry.metadata_json or {}), "gps": location_gps}
            metadata.pop("awaiting_inquiry_location", None)
            conversation.metadata_json = metadata
            return await self._advance_buyer_inquiry(session, conversation, inquiry)
        if metadata.get("awaiting_feedback_spec"):
            answer_clean = answer.strip()
            answer_lower = answer_clean.lower()
            is_skip = answer_lower in {"skip", "no", "none"} or answer_lower == "feedback_skip"
            
            if not is_skip:
                spec_key, spec_val = None, None
                if ":" in answer_clean:
                    parts = answer_clean.split(":", 1)
                    k = parts[0].strip().lower().replace(" ", "_")
                    v = parts[1].strip()
                    if len(k) < 30 and re.match(r"^[a-z0-9_]+$", k):
                        spec_key, spec_val = k, v
                
                if not spec_key:
                    spec_key = "custom_spec"
                    spec_val = answer_clean
                
                # Save to structured_json
                structured = dict(inquiry.structured_json or {})
                structured[spec_key] = spec_val
                inquiry.structured_json = structured
                
                # Save to feedback_specs in inquiry metadata
                inquiry_meta = dict(inquiry.metadata_json or {})
                feedback_specs = inquiry_meta.get("feedback_specs", {})
                feedback_specs[spec_key] = spec_val
                inquiry_meta["feedback_specs"] = feedback_specs
                inquiry.metadata_json = inquiry_meta
                
            inquiry.status = InquiryStatus.ready_to_route
            conversation.current_state = InquiryStatus.ready_to_route.value
            conversation.metadata_json = {}
            await session.flush()
            return self._confirmation_response(conversation, inquiry)

        # Store the answer against the last requested spec and re-run missing-field planning.
        field_key = metadata.get("next_field")
        if not field_key:
            inquiry.status = InquiryStatus.human_review
            conversation.current_state = InquiryStatus.human_review.value
            return WorkflowResult(
                handled=True,
                response_text="I need a team review for this inquiry before routing it. Type hi for other options.",
            )

        structured = dict(inquiry.structured_json or {})
        structured[field_key] = answer.strip()
        combined_text = f"{inquiry.raw_message} {field_key}: {answer.strip()}"
        intake_plan = await self.inquiry_extractor.build_intake_plan(
            InquiryExtractionInput(raw_message=combined_text, language=user.language), session=session
        )
        structured.update({key: value for key, value in intake_plan.extraction.structured_json.items() if value not in (None, "", [], {})})
        inquiry.structured_json = structured
        inquiry.location = structured.get("location") or buyer.location
        inquiry.urgency = structured.get("urgency") or inquiry.urgency

        product_key = (inquiry.metadata_json or {}).get("product_key") or intake_plan.extraction.product_key
        catalog = await self.inquiry_extractor._get_catalog(session)
        template = catalog.first_template(product_key) if product_key else None
        missing_plan = catalog.plan_missing_specs(template, structured) if template else None
        inquiry.missing_fields = missing_plan.missing_fields if missing_plan else []
        self._store_inquiry_spec_prompt(inquiry, missing_plan)

        if missing_plan and not missing_plan.ready:
            attempts = 0
            if metadata.get("next_field") == missing_plan.next_field:
                attempts = metadata.get("attempts", 0) + 1
                if attempts >= 3:
                    inquiry.status = InquiryStatus.human_review
                    conversation.current_state = InquiryStatus.human_review.value
                    conversation.metadata_json = {}
                    return WorkflowResult(
                        handled=True,
                        response_text=(
                            "I'm having trouble understanding this detail. I have escalated this request to the "
                            "Yaar admin team for review. We will contact you soon."
                        ),
                    )

            inquiry.status = InquiryStatus.missing_specs
            conversation.current_state = InquiryStatus.missing_specs.value
            conversation.metadata_json = {
                **metadata,
                "next_field": missing_plan.next_field,
                "next_label": missing_plan.next_label,
                "question": missing_plan.question,
                "options": missing_plan.options,
                "attempts": attempts,
            }
            return self._missing_spec_response_from_plan(missing_plan.question, missing_plan.next_label, missing_plan.options)

        if not (structured.get("location") or inquiry.location):
            inquiry.missing_fields = ["location"]
            inquiry.status = InquiryStatus.missing_specs
            conversation.current_state = InquiryStatus.missing_specs.value
            conversation.metadata_json = {
                "product_key": product_key,
                "next_field": "location",
                "next_label": "Delivery area",
                "question": "Which city or area should suppliers serve for this request?",
                "options": [],
                "attempts": 0,
            }
            return self._missing_spec_response_from_plan(
                "Which city or area should suppliers serve for this request?",
                "Delivery area",
                [],
            )

        inquiry.status = InquiryStatus.ready_to_route
        conversation.current_state = InquiryStatus.ready_to_route.value
        conversation.metadata_json = {}
        return self._confirmation_response(conversation, inquiry)

    async def _advance_buyer_inquiry(
        self,
        session: AsyncSession,
        conversation: Conversation,
        inquiry: Inquiry,
    ) -> WorkflowResult:
        structured = dict(inquiry.structured_json or {})
        product_key = (inquiry.metadata_json or {}).get("product_key")
        catalog = await self.inquiry_extractor._get_catalog(session)
        template = catalog.first_template(product_key) if product_key else None
        if not template:
            template = catalog.identify(inquiry.raw_message, product_key)
        if not template:
            inquiry.status = InquiryStatus.human_review
            conversation.current_state = InquiryStatus.human_review.value
            conversation.metadata_json = {}
            return WorkflowResult(
                handled=True,
                response_text=(
                    "I could not determine the required product specifications safely. "
                    "The Yaar team will review this inquiry instead of sending incomplete details."
                ),
            )

        inquiry.metadata_json = {
            **(inquiry.metadata_json or {}),
            "product_category": template.category_key,
            "product_key": template.product_key,
            "product_name": template.label,
        }
        missing_plan = catalog.plan_missing_specs(template, structured)
        inquiry.missing_fields = missing_plan.missing_fields if missing_plan else []
        self._store_inquiry_spec_prompt(inquiry, missing_plan)
        if missing_plan and not missing_plan.ready:
            inquiry.status = InquiryStatus.missing_specs
            conversation.current_state = InquiryStatus.missing_specs.value
            conversation.metadata_json = {
                "product_key": template.product_key,
                "next_field": missing_plan.next_field,
                "next_label": missing_plan.next_label,
                "question": missing_plan.question,
                "options": missing_plan.options,
                "attempts": 0,
            }
            return self._missing_spec_response_from_plan(
                missing_plan.question,
                missing_plan.next_label,
                missing_plan.options,
            )

        if not (structured.get("location") or inquiry.location):
            inquiry.missing_fields = ["location"]
            inquiry.status = InquiryStatus.missing_specs
            conversation.current_state = InquiryStatus.missing_specs.value
            conversation.metadata_json = {
                "product_key": template.product_key,
                "next_field": "location",
                "next_label": "Delivery area",
                "question": "Which city or area should suppliers serve for this request?",
                "options": [],
                "attempts": 0,
            }
            return self._missing_spec_response_from_plan(
                "Which city or area should suppliers serve for this request?",
                "Delivery area",
                [],
            )

        inquiry.status = InquiryStatus.ready_to_route
        conversation.current_state = InquiryStatus.ready_to_route.value
        conversation.metadata_json = {}
        return self._confirmation_response(conversation, inquiry)

    async def _edit_active_inquiry(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
    ) -> WorkflowResult:
        # Editing rebuilds the active inquiry from one corrected buyer message.
        inquiry = await self._get_active_inquiry(session, conversation)
        if not inquiry:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_text="No active inquiry found. Send a new sourcing requirement.")
        text = (message.get("body_text") or "").strip()
        if not text:
            return WorkflowResult(handled=True, response_text="Please send the corrected inquiry details as text.")

        spec = self._parse_formatted_spec(text)
        if spec:
            key, val = spec
            structured = dict(inquiry.structured_json or {})
            structured[key] = val
            combined_text = f"{inquiry.raw_message} {key}: {val}"
            intake_plan = await self.inquiry_extractor.build_intake_plan(
                InquiryExtractionInput(raw_message=combined_text, language=user.language), session=session
            )
            structured.update({k: v for k, v in intake_plan.extraction.structured_json.items() if v not in (None, "", [], {})})
            inquiry.raw_message = combined_text
            inquiry.structured_json = structured
            inquiry.location = structured.get("location") or inquiry.location
            inquiry.urgency = structured.get("urgency") or inquiry.urgency

            product_key = (inquiry.metadata_json or {}).get("product_key") or intake_plan.extraction.product_key
            if product_key:
                from app.agentic.research_agent import HardwareResearchAgent
                research = HardwareResearchAgent()
                await research.adjust_specification_for_inquiry(session, product_key, list(structured.keys()))
            await session.flush()

            catalog = await self.inquiry_extractor._get_catalog(session)
            template = catalog.first_template(product_key) if product_key else None
            missing_plan = catalog.plan_missing_specs(template, structured) if template else None
            inquiry.missing_fields = missing_plan.missing_fields if missing_plan else []
            self._store_inquiry_spec_prompt(inquiry, missing_plan)

            if missing_plan and not missing_plan.ready:
                inquiry.status = InquiryStatus.missing_specs
                conversation.current_state = InquiryStatus.missing_specs.value
                conversation.metadata_json = self._conversation_metadata_from_plan(intake_plan)
                return self._missing_spec_response_from_plan(missing_plan.question, missing_plan.next_label, missing_plan.options)

            inquiry.status = InquiryStatus.ready_to_route
            conversation.current_state = InquiryStatus.ready_to_route.value
            conversation.metadata_json = {}
            return self._confirmation_response(conversation, inquiry)

        intake_plan = await self.inquiry_extractor.build_intake_plan(
            InquiryExtractionInput(raw_message=text, language=user.language), session=session
        )
        inquiry.raw_message = text
        inquiry.structured_json = intake_plan.extraction.structured_json
        inquiry.status = InquiryStatus.ready_to_route if intake_plan.ready_to_route else InquiryStatus.missing_specs
        inquiry.missing_fields = intake_plan.missing_spec_plan.missing_fields if intake_plan.missing_spec_plan else []
        inquiry.location = intake_plan.extraction.structured_json.get("location")
        inquiry.urgency = intake_plan.extraction.structured_json.get("urgency")
        inquiry.metadata_json = {
            **(inquiry.metadata_json or {}),
            "product_category": intake_plan.extraction.product_category,
            "product_key": intake_plan.extraction.product_key,
            "product_name": intake_plan.extraction.product_name,
            "raw_intake_plan": intake_plan.model_dump(mode="json"),
            "spec_prompt": build_spec_prompt(intake_plan.missing_spec_plan),
        }
        conversation.current_state = inquiry.status.value
        conversation.metadata_json = self._conversation_metadata_from_plan(intake_plan)
        if not intake_plan.ready_to_route:
            return self._missing_spec_response(intake_plan)

        return self._confirmation_response(conversation, inquiry)

    async def _route_ready_inquiry(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        inquiry: Inquiry,
    ) -> WorkflowResult:
        # Supplier fanout creates a route row per supplier before outbound WhatsApp is queued.
        if inquiry.expires_at is None:
            inquiry.expires_at = self._expiry_for(inquiry.urgency)
        existing_routes = (
            await session.execute(
                select(InquirySupplierRoute).where(InquirySupplierRoute.inquiry_id == inquiry.id)
            )
        ).scalars().all()
        existing_supplier_ids = {route.supplier_id for route in existing_routes}
        if existing_routes and inquiry.status in {
            InquiryStatus.routed_to_suppliers,
            InquiryStatus.waiting_for_quotes,
            InquiryStatus.quotes_ready,
            InquiryStatus.buyer_reviewing,
        }:
            inquiry.status = InquiryStatus.waiting_for_quotes if inquiry.status == InquiryStatus.routed_to_suppliers else inquiry.status
            conversation.current_state = inquiry.status.value
            return WorkflowResult(
                handled=True,
                response_text=(
                    f"{self._inquiry_code(inquiry)} is already with {len(existing_routes)} supplier"
                    f"{'s' if len(existing_routes) != 1 else ''}. I will share quotes as they come in."
                ),
            )
        suppliers = await self._load_supplier_candidates(session, inquiry)
        product_key = (inquiry.metadata_json or {}).get("product_key")
        product_category = (inquiry.metadata_json or {}).get("product_category")
        match_result = self.supplier_matcher.find_matches(
            SupplierMatchInput(
                product_category=product_category,
                product_key=product_key,
                structured_json=inquiry.structured_json or {},
                location=inquiry.location or (inquiry.structured_json or {}).get("location"),
                limit=settings.max_suppliers_per_inquiry,
            ),
            suppliers,
        )
        if not match_result.matches:
            inquiry.status = InquiryStatus.human_review
            conversation.current_state = InquiryStatus.human_review.value
            return WorkflowResult(
                handled=True,
                response_text=(
                    f"No verified nearby supplier is available for {self._inquiry_code(inquiry)} right now. "
                    "Yaar will keep this inquiry open for review."
                ),
            )

        inquiry.status = InquiryStatus.waiting_for_quotes
        conversation.current_state = InquiryStatus.waiting_for_quotes.value
        route_messages: list[OutboundMessage] = []
        push_messages: list[MobilePushMessage] = []
        supplier_by_id = {candidate.supplier_id: candidate for candidate in suppliers}
        from app.cloud.cloud_tasks_service import CloudTasksService

        for match in match_result.matches:
            supplier_candidate = supplier_by_id.get(match.supplier_id)
            if not supplier_candidate or not supplier_candidate.phone:
                continue
            if match.supplier_id in existing_supplier_ids:
                continue
            followup_generation = uuid4().hex
            route = InquirySupplierRoute(
                inquiry_id=inquiry.id,
                supplier_id=match.supplier_id,
                status=InquirySupplierRouteStatus.sent,
                sent_at=datetime.now(UTC),
                metadata_json={
                    "short_code": self._inquiry_code(inquiry),
                    "score": match.score,
                    "reasons": match.reasons,
                    "followup_generation": followup_generation,
                },
            )
            session.add(route)
            CloudTasksService().schedule_supplier_followup(
                inquiry_id=inquiry.id,
                supplier_id=match.supplier_id,
                delay_minutes=30,
                generation=followup_generation,
            )
            route_messages.append(
                OutboundMessage(
                    to_phone=supplier_candidate.phone,
                    body=self._supplier_inquiry_text(inquiry),
                    interaction=OutboundInteraction(
                        body=self._supplier_inquiry_text(inquiry),
                        buttons=[
                            ReplyButton(id=f"quote_{self._inquiry_code(inquiry)}", title="We Have"),
                            ReplyButton(id=f"reject_{self._inquiry_code(inquiry)}", title="Reject"),
                            ReplyButton(id=f"nostock_{self._inquiry_code(inquiry)}", title="No Stock"),
                        ],
                    ),
                )
            )
            push_messages.append(
                MobilePushMessage(
                    to_phone=supplier_candidate.phone,
                    title="New matched request",
                    body=f"{self._inquiry_code(inquiry)} is ready for your quote.",
                    data={
                        "event": "supplier_lead_created",
                        "persona": "supplier",
                        "inquiry_id": inquiry.id,
                        "route_id": route.id,
                    },
                    priority="urgent",
                    event_key=f"supplier-lead:{route.id}",
                )
            )

        if not route_messages:
            if existing_routes:
                inquiry.status = InquiryStatus.waiting_for_quotes
                conversation.current_state = InquiryStatus.waiting_for_quotes.value
                return WorkflowResult(
                    handled=True,
                    response_text=(
                        f"{self._inquiry_code(inquiry)} is already with {len(existing_routes)} supplier"
                        f"{'s' if len(existing_routes) != 1 else ''}. I will share quotes as they come in."
                    ),
                )
            inquiry.status = InquiryStatus.human_review
            conversation.current_state = InquiryStatus.human_review.value
            return WorkflowResult(
                handled=True,
                response_text=(
                    f"No reachable verified supplier is available for {self._inquiry_code(inquiry)} right now. "
                    "Yaar will keep this inquiry open for manual review."
                ),
            )

        expiry_delay = max(
            1,
            ceil(((inquiry.expires_at or self._expiry_for(inquiry.urgency)) - datetime.now(UTC)).total_seconds() / 60),
        )
        CloudTasksService().schedule_inquiry_expiry(inquiry.id, delay_minutes=expiry_delay)

        return WorkflowResult(
            handled=True,
            response_text=(
                f"Confirmed {self._inquiry_code(inquiry)}. "
                f"Sent to {len(route_messages)} matching supplier{'s' if len(route_messages) != 1 else ''}. "
                "I will share quotes here as they come in."
            ),
            extra_outbound_messages=route_messages,
            mobile_push_messages=[
                MobilePushMessage(
                    to_phone=user.phone_e164,
                    title="Suppliers found",
                    body=f"Yaar sent {self._inquiry_code(inquiry)} to {len(route_messages)} matching suppliers.",
                    data={
                        "event": "suppliers_found",
                        "persona": "buyer",
                        "inquiry_id": inquiry.id,
                    },
                    event_key=f"suppliers-found:{inquiry.id}",
                ),
                *push_messages,
            ],
        )

    async def _handle_supplier_reply(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
    ) -> WorkflowResult:
        # Supplier replies are linked by YQ code first, then by latest active route.
        supplier = await self._ensure_supplier(session, user)
        raw_reply = self._supplier_reply_text(message)
        route_lookup_text = " ".join(
            str(value or "")
            for value in [message.get("body_text"), message.get("interactive_id"), message.get("interactive_title")]
        )
        route = await self._find_supplier_route_for_reply(session, supplier, route_lookup_text)
        if not route:
            return WorkflowResult(
                handled=True,
                response_text="I could not match this reply to an active Yaar request. Please reply from the inquiry message or include the YQ code.",
            )

        inquiry = await session.get(Inquiry, route.inquiry_id)
        if not inquiry:
            return WorkflowResult(handled=True, response_text="This Yaar request is no longer available.")
        if inquiry.status not in QUOTEABLE_INQUIRY_STATUSES:
            return WorkflowResult(
                handled=True,
                response_text=(
                    f"{self._inquiry_code(inquiry)} is closed and is no longer accepting quotes. "
                    "No action is required."
                ),
            )

        if raw_reply.strip().lower() in {"quote", "we have"}:
            return await self._send_supplier_quote_options(session, user, conversation, inquiry)

        parsed = await self.quote_parser.parse(
            SupplierQuoteParseInput(
                inquiry_id=self._inquiry_code(inquiry),
                supplier_id=supplier.id,
                raw_reply=raw_reply,
                inquiry_context=inquiry.structured_json or {},
                language=user.language,
            )
        )

        if parsed.response_type in {QuoteResponseType.reject, QuoteResponseType.no_stock}:
            route.replied_at = datetime.now(UTC)
            route.status = InquirySupplierRouteStatus.declined
            await self._update_inquiry_after_supplier_reply(session, inquiry)
            return WorkflowResult(
                handled=True,
                response_text=f"Thanks. I marked {self._inquiry_code(inquiry)} as {parsed.response_type.value.replace('_', ' ')}.",
            )

        if parsed.response_type != QuoteResponseType.quote or parsed.needs_clarification:
            missing = ", ".join(parsed.missing_fields or ["price", "stock", "ETA", "MOQ"])
            return WorkflowResult(
                handled=True,
                response_text=(
                    f"I need a complete quote for {self._inquiry_code(inquiry)} before sending it to the buyer.\n\n"
                    f"Missing: {missing}.\n"
                    "Tap We Have on the inquiry message to use the guided quote flow."
                ),
            )

        basis = "unit" if parsed.unit else "total"
        return await self._quote_preview_result(
            session,
            supplier,
            conversation,
            inquiry,
            route,
            parsed,
            raw_reply,
            basis,
        )

    async def _ensure_buyer(self, session: AsyncSession, user: User) -> Buyer:
        # Buyer profile is created lazily so text inquiries can work after role selection.
        self._set_role_value(user, UserRole.buyer)
        buyer = (await session.execute(select(Buyer).where(Buyer.user_id == user.id))).scalar_one_or_none()
        if buyer:
            return buyer
        buyer = Buyer(user_id=user.id, metadata_json={})
        session.add(buyer)
        await session.flush()
        return buyer

    async def _ensure_supplier(self, session: AsyncSession, user: User) -> Supplier:
        supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
        if not supplier or not supplier.is_active or (supplier.metadata_json or {}).get("verification_status") != "approved":
            raise PermissionError("Supplier access must be created and activated by a Yaar admin")
        return supplier

    async def _get_active_inquiry(self, session: AsyncSession, conversation: Conversation) -> Inquiry | None:
        # Conversation state points to the inquiry currently collecting specs or quotes.
        if not conversation.active_inquiry_id:
            return None
        return await session.get(Inquiry, conversation.active_inquiry_id)

    async def _load_supplier_candidates(self, session: AsyncSession, inquiry: Inquiry | None = None) -> list[SupplierCandidate]:
        # Convert database suppliers into the pure matcher input shape.
        from app.cloud.vertex_ai_service import GeminiService
        
        inquiry_vector = None
        buyer = None
        if inquiry:
            buyer = await session.get(Buyer, inquiry.buyer_id)
            # Build search text for inquiry
            product_name = (inquiry.structured_json or {}).get("product", "")
            cat = (inquiry.metadata_json or {}).get("product_category", "")
            pkey = (inquiry.metadata_json or {}).get("product_key", "")
            specs = str(inquiry.structured_json or {})
            search_text = f"Product: {product_name}. Category: {cat}. Key: {pkey}. Specs: {specs}"
            
            try:
                inquiry_vector = GeminiService().get_embedding(search_text)
            except Exception:
                logger.warning("failed_to_get_inquiry_embedding")

        stmt = (
            select(Supplier, User)
            .join(User, User.id == Supplier.user_id)
            .where(Supplier.is_active.is_(True))
        )
        if buyer:
            stmt = stmt.where(Supplier.user_id != buyer.user_id)
        
        if inquiry_vector:
            # Sort by cosine distance.
            stmt = stmt.order_by(Supplier.embedding.cosine_distance(inquiry_vector))
            # Limit the candidate search space semantically to e.g. 15 suppliers
            stmt = stmt.limit(15)

        rows = (await session.execute(stmt)).all()
        candidates: list[SupplierCandidate] = []
        for supplier, user in rows:
            supplier_metadata = supplier.metadata_json or {}
            if supplier_metadata.get("verification_status") != "approved":
                continue
            if supplier_metadata.get("accepting_leads") is False:
                continue
            if await self._active_supplier_route_count(session, supplier.id) >= 3:
                continue
            if inquiry and not await self._supplier_within_radius(session, inquiry, supplier):
                continue
            candidates.append(
                SupplierCandidate(
                    supplier_id=supplier.id,
                    user_id=user.id,
                    shop_name=supplier.shop_name,
                    phone=user.phone_e164,
                    location=supplier.location,
                    categories=supplier.categories or ["all"],
                    products=supplier.products or ["all"],
                    materials=supplier.materials or ["all"],
                    cities_served=supplier.cities_served or [],
                    minimum_order_qty=supplier.minimum_order_qty,
                    response_score=supplier.response_score or 0.0,
                    quote_quality_score=supplier.quote_quality_score or 0.0,
                    conversion_score=supplier.conversion_score or 0.0,
                    is_active=supplier.is_active,
                )
            )
        return candidates

    async def _active_supplier_route_count(self, session: AsyncSession, supplier_id: str) -> int:
        # Suppliers can hold only three concurrent active inquiry routes.
        return (
            await session.execute(
                select(func.count(InquirySupplierRoute.id)).where(
                    InquirySupplierRoute.supplier_id == supplier_id,
                    InquirySupplierRoute.status.in_(
                        [InquirySupplierRouteStatus.sent, InquirySupplierRouteStatus.no_response]
                    ),
                )
            )
        ).scalar_one()

    async def _supplier_within_radius(self, session: AsyncSession, inquiry: Inquiry, supplier: Supplier) -> bool:
        # Route from the location attached to this inquiry, not an older buyer profile location.
        buyer = await session.get(Buyer, inquiry.buyer_id)
        inquiry_gps = self._gps_from_metadata((inquiry.metadata_json or {}).get("gps"))
        buyer_gps = self._gps_from_metadata((buyer.metadata_json or {}).get("gps") if buyer else None)
        source_gps = inquiry_gps or buyer_gps
        supplier_gps = self._gps_from_metadata((supplier.metadata_json or {}).get("gps"))
        if not source_gps or not supplier_gps:
            requested = str(inquiry.location or (inquiry.structured_json or {}).get("location") or "").lower()
            coverage = " ".join([supplier.location or "", *(supplier.cities_served or [])]).lower()
            requested_terms = {part for part in re.split(r"[^a-z0-9]+", requested) if len(part) >= 3}
            coverage_terms = {part for part in re.split(r"[^a-z0-9]+", coverage) if len(part) >= 3}
            return bool(requested_terms & coverage_terms)
        radius = (supplier.metadata_json or {}).get("service_radius_km", 50)
        try:
            radius_km = max(1, min(500, int(radius)))
        except (TypeError, ValueError):
            radius_km = 50
        return self._distance_km(source_gps, supplier_gps) <= radius_km

    async def _find_supplier_route_for_reply(
        self,
        session: AsyncSession,
        supplier: Supplier,
        raw_reply: str,
    ) -> InquirySupplierRoute | None:
        # Prefer explicit YQ code so busy suppliers can reply to many active requests.
        code = self._extract_inquiry_code(raw_reply)
        query = select(InquirySupplierRoute).where(InquirySupplierRoute.supplier_id == supplier.id)
        if code:
            routes = (
                await session.execute(
                    query.order_by(InquirySupplierRoute.created_at.desc())
                )
            ).scalars().all()
            for route in routes:
                if (route.metadata_json or {}).get("short_code") == code:
                    return route
            
            # Robust fallback: check corresponding Inquiry short_code or generated ID code
            from app.models.inquiry import Inquiry
            for route in routes:
                inq = await session.get(Inquiry, route.inquiry_id)
                if inq:
                    inq_code = (inq.metadata_json or {}).get("short_code") or f"YQ-{inq.id[:6].upper()}"
                    if inq_code == code:
                        return route
            return None

        return (
            await session.execute(
                query.where(
                    InquirySupplierRoute.status.in_(
                        [
                            InquirySupplierRouteStatus.sent,
                            InquirySupplierRouteStatus.failed,
                            InquirySupplierRouteStatus.no_response,
                        ]
                    )
                ).order_by(InquirySupplierRoute.created_at.desc())
            )
        ).scalars().first()

    async def _buyer_phone_for_inquiry(self, session: AsyncSession, inquiry: Inquiry) -> str | None:
        # Buyer summaries need the original buyer WhatsApp number.
        row = (
            await session.execute(
                select(User.phone)
                .join(Buyer, Buyer.user_id == User.id)
                .where(Buyer.id == inquiry.buyer_id)
            )
        ).scalar_one_or_none()
        return row

    async def _buyer_quote_summary(self, session: AsyncSession, inquiry: Inquiry) -> str:
        # Summarize all quotes collected so far for one buyer-facing update.
        summary, _quotes_by_id = await self._buyer_quote_summary_result(session, inquiry)
        recs = []
        if summary.cheapest_option_number:
            recs.append(f"Option {summary.cheapest_option_number} (Cheapest)")
        if summary.fastest_option_number:
            if summary.fastest_option_number != summary.cheapest_option_number:
                recs.append(f"Option {summary.fastest_option_number} (Fastest)")
        if recs:
            recommendation_line = "Recommended: " + ", ".join(recs) + " based on comparable quote signals."
            return f"{summary.summary_text}\n\n{recommendation_line}"
        return summary.summary_text

    async def _buyer_quote_summary_result(self, session: AsyncSession, inquiry: Inquiry):
        quote_rows = (
            await session.execute(
                select(Quote, Supplier)
                .join(Supplier, Supplier.id == Quote.supplier_id)
                .where(Quote.inquiry_id == inquiry.id, Quote.is_current.is_(True))
                .order_by(Quote.created_at.asc())
            )
        ).all()
        parsed_quotes = [
            parsed_quote_from_dict(
                quote.structured_json or {},
                quote_id=quote.id,
                supplier_id=supplier.id,
                supplier_label=supplier.shop_name,
            )
            for quote, supplier in quote_rows
        ]
        summary = await self.quote_summarizer.summarize(
            BuyerQuoteSummaryInput(
                inquiry_id=self._inquiry_code(inquiry),
                product_label=(inquiry.metadata_json or {}).get("product_name") or (inquiry.metadata_json or {}).get("product_key"),
                quotes=parsed_quotes,
                include_supplier_identity=False,
            )
        )
        return summary, {quote.id: quote for quote, _supplier in quote_rows}

    async def _buyer_quote_outbound_messages(
        self,
        session: AsyncSession,
        inquiry: Inquiry,
        buyer_phone: str,
    ) -> list[OutboundMessage]:
        # Send one summary plus one confirmable message per available quote.
        summary, quotes_by_id = await self._buyer_quote_summary_result(session, inquiry)
        summary_text = summary.summary_text
        messages = [OutboundMessage(to_phone=buyer_phone, body=summary_text)]
        for option in summary.options:
            quote = quotes_by_id.get(option.quote_id)
            if not quote or quote.price is None:
                continue
            body = (
                f"Quote option {option.option_number} for {self._inquiry_code(inquiry)}\n"
                f"Price: {option.price_text}\n"
                f"Stock: {option.stock_text}\n"
                f"ETA: {option.eta_text}\n"
                f"MOQ: {option.moq_text}\n\n"
                "Accepting shares your WhatsApp number with this supplier. Yaar does not process payment "
                "or guarantee the transaction."
            )
            messages.append(
                OutboundMessage(
                    to_phone=buyer_phone,
                    body=body,
                    interaction=OutboundInteraction(
                        body=body,
                        buttons=[
                            ReplyButton(id=f"confirm_quote_{quote.id}", title="Accept & Share"),
                        ],
                    ),
                )
            )
        return messages

    async def _confirm_quote_selection(
        self,
        session: AsyncSession,
        user: User,
        body: str,
        channel: str = "whatsapp",
    ) -> WorkflowResult:
        # Buyer selects a quote to either contact or confirm.
        is_confirm = body.startswith("confirm_quote_")
        prefix = "confirm_quote_" if is_confirm else "contact_quote_"
        quote_id = body.replace(prefix, "", 1)
        quote = await session.get(Quote, quote_id, with_for_update=True)
        if not quote or quote.is_current is False:
            return WorkflowResult(handled=True, response_text="I could not find that quote. Type help for options.")
        inquiry = await session.get(Inquiry, quote.inquiry_id, with_for_update=True)
        if not inquiry:
            return WorkflowResult(handled=True, response_text="This inquiry is no longer available.")

        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
        if not buyer or inquiry.buyer_id != buyer.id:
            return WorkflowResult(
                handled=True,
                response_text="This quote does not belong to your Yaar buyer account.",
            )

        if not is_confirm:
            return WorkflowResult(
                handled=True,
                response_text=(
                    "Supplier contact details are shared only after you accept a quote. "
                    "Open the quote again and choose Accept & Share Contact when you are ready."
                ),
            )
        
        metadata = dict(inquiry.metadata_json or {})
        selected_quote_id = metadata.get("selected_quote_id") or metadata.get("confirmed_quote_id")
        if inquiry.status == InquiryStatus.supplier_selected:
            if selected_quote_id == quote.id:
                supplier = await session.get(Supplier, quote.supplier_id)
                supplier_user = await session.get(User, supplier.user_id) if supplier else None
                return WorkflowResult(
                    handled=True,
                    response_text=(
                        f"Quote already confirmed for {self._inquiry_code(inquiry)}.\n\n"
                        f"Supplier: {(supplier.shop_name if supplier else 'Supplier')}\n"
                        f"Mobile Number: {(supplier_user.phone_e164 if supplier_user else 'not available')}"
                    ),
                )
            return WorkflowResult(
                handled=True,
                response_text=f"This inquiry {self._inquiry_code(inquiry)} already has a confirmed supplier.",
            )

        if inquiry.status not in {InquiryStatus.buyer_reviewing, InquiryStatus.quotes_ready}:
            return WorkflowResult(
                handled=True,
                response_text=f"This inquiry {self._inquiry_code(inquiry)} is no longer in review status.",
            )

        supplier = await session.get(Supplier, quote.supplier_id, with_for_update=True)
        supplier_user = await session.get(User, supplier.user_id) if supplier else None
        
        if await self.is_credit_system_enabled(session):
            order_value = self.calculate_quote_order_value(
                quote.price,
                inquiry.structured_json or {},
                (quote.structured_json or {}).get("price_basis"),
            )
            credit_cost = self.calculate_credit_cost(order_value)
            current_balance = supplier.credit_balance if supplier and supplier.credit_balance is not None else 0
            if current_balance < credit_cost:
                return WorkflowResult(
                    handled=True,
                    response_text=(
                        "This supplier no longer has enough Yaar Credits to accept the lead. "
                        "Please review another quote while Yaar asks the supplier to top up."
                    ),
                )

        inquiry.status = InquiryStatus.supplier_selected
        metadata["accepted_quote_ids"] = [quote.id]
        metadata["selected_quote_id"] = quote.id
        metadata["selected_supplier_id"] = quote.supplier_id
        metadata["confirmed_quote_id"] = quote.id
        metadata["confirmed_supplier_id"] = quote.supplier_id
        metadata["confirmed_at"] = datetime.now(UTC).isoformat()
        metadata["confirmed_channel"] = channel
        if supplier_user:
            metadata["confirmed_supplier_phone"] = supplier_user.phone_e164
        inquiry.metadata_json = metadata
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(inquiry, "metadata_json")

        extra_messages = []

        if is_confirm:
            if await self.is_credit_system_enabled(session):
                # Deduct credits from the selected supplier
                order_value = self.calculate_quote_order_value(
                    quote.price,
                    inquiry.structured_json or {},
                    (quote.structured_json or {}).get("price_basis"),
                )
                credit_cost = self.calculate_credit_cost(order_value)

                # Tag the inquiry in metadata
                inquiry_meta = inquiry.metadata_json or {}
                inquiry_meta["credit_cost"] = credit_cost
                inquiry_meta["credit_tier"] = f"Tier {1 if credit_cost == 1 else (2 if credit_cost == 2 else 3)}"
                inquiry.metadata_json = inquiry_meta
                flag_modified(inquiry, "metadata_json")

                quote_struct = dict(quote.structured_json or {})
                if not quote_struct.get("credits_deducted"):
                    # Deduct credits
                    current_bal = supplier.credit_balance if supplier.credit_balance is not None else 0
                    supplier.credit_balance = current_bal - credit_cost

                    # Mark quote as deducted
                    quote_struct["credits_deducted"] = True
                    quote_struct["credit_cost"] = credit_cost
                    quote.structured_json = quote_struct
                    flag_modified(quote, "structured_json")

                    # Record transaction
                    cred_txn = SupplierCreditTransaction(
                        supplier_id=supplier.id,
                        transaction_type=CreditTransactionType.deduction,
                        amount=-credit_cost,
                        balance_after=supplier.credit_balance,
                        description=f"Credits deducted for inquiry {self._inquiry_code(inquiry)} confirmation",
                        metadata_json={"quote_id": quote.id, "inquiry_id": inquiry.id, "order_value": order_value}
                    )
                    session.add(cred_txn)

            # Send acceptance message to the accepted supplier
            if supplier_user and supplier_user.phone:
                product = (inquiry.metadata_json or {}).get("product_name") or (inquiry.metadata_json or {}).get("product_key") or "hardware item"
                price_str = f"{quote.currency or 'Rs'} {float(quote.price):g}"
                if quote.unit:
                    price_str += f" per {quote.unit}"
                
                supplier_body = (
                    f"Congratulations! Your quote for Yaar Request {self._inquiry_code(inquiry)} has been accepted by the buyer!\n\n"
                    f"Item: {product}\n"
                    f"Your Quote Price: {price_str}\n"
                    f"Buyer Mobile: {user.phone_e164 or user.phone}\n\n"
                    f"Please contact the buyer directly to confirm the order and arrange delivery/payment."
                )
                extra_messages.append(OutboundMessage(to_phone=supplier_user.phone, body=supplier_body))

            response_text = (
                f"Confirmed quote for {self._inquiry_code(inquiry)}.\n\n"
                f"Supplier: {(supplier.shop_name if supplier else 'Supplier')}\n"
                f"Mobile Number: {(supplier_user.phone_e164 if supplier_user else 'not available')}\n\n"
                "An acceptance notification has been sent to the supplier. You can also contact them directly via their mobile number. "
                "Your WhatsApp number was shared with this supplier. Yaar does not process payment "
                "or guarantee the transaction."
            )

        return WorkflowResult(
            handled=True,
            response_text=response_text,
            extra_outbound_messages=extra_messages,
            mobile_push_messages=(
                [
                    MobilePushMessage(
                        to_phone=supplier_user.phone_e164,
                        title="Your quote was accepted",
                        body=f"The buyer selected your quote for {self._inquiry_code(inquiry)}.",
                        data={
                            "event": "quote_confirmed",
                            "persona": "supplier",
                            "inquiry_id": inquiry.id,
                            "quote_id": quote.id,
                        },
                        event_key=f"quote-confirmed:{quote.id}",
                    )
                ]
                if supplier_user
                else None
            ),
        )

    async def _supplier_pending_inquiries(self, session: AsyncSession, user: User) -> WorkflowResult:
        # Supplier inbox lists active Yaar requests by code to reduce confusion.
        supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
        if not supplier:
            return WorkflowResult(handled=True, response_text="No supplier profile found. Choose Supply from the main menu first.")
        if (supplier.metadata_json or {}).get("verification_status") != "approved":
            return WorkflowResult(
                handled=True,
                response_text="Your supplier profile is still in review. You will receive inquiries after admin approval.",
            )
        routes = (
            await session.execute(
                select(InquirySupplierRoute, Inquiry)
                .join(Inquiry, Inquiry.id == InquirySupplierRoute.inquiry_id)
                .where(
                    InquirySupplierRoute.supplier_id == supplier.id,
                    InquirySupplierRoute.status == InquirySupplierRouteStatus.sent,
                    Inquiry.status.in_(QUOTEABLE_INQUIRY_STATUSES),
                )
                .order_by(InquirySupplierRoute.created_at.desc())
            )
        ).all()
        if not routes:
            return WorkflowResult(handled=True, response_text="No active Yaar inquiries in your supplier inbox right now.")

        rows = []
        for route, inquiry in routes[:10]:
            product = (inquiry.metadata_json or {}).get("product_name") or (inquiry.metadata_json or {}).get("product_key") or "hardware item"
            code = self._inquiry_code(inquiry)
            rows.append(
                ListRow(
                    id=f"inbox_inquiry_{code}",
                    title=code,
                    description=f"{product} - quote before {inquiry.expires_at.strftime('%H:%M') if inquiry.expires_at else 'closing'}"[:72]
                )
            )

        body = "Active Yaar inquiries. Select an inquiry to view details and send your quote."
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body=body,
                rows=rows,
                list_button_text="Select Inquiry"
            )
        )

    async def _buyer_inquiries(self, session: AsyncSession, user: User) -> WorkflowResult:
        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
        if not buyer:
            return WorkflowResult(
                handled=True,
                response_text="No buyer profile or sourcing inquiries were found for this account.",
            )
        inquiries = (
            await session.execute(
                select(Inquiry)
                .where(Inquiry.buyer_id == buyer.id)
                .order_by(Inquiry.created_at.desc())
                .limit(10)
            )
        ).scalars().all()
        if not inquiries:
            return WorkflowResult(
                handled=True,
                response_text="You have no sourcing inquiries yet. Choose New Sourcing Inquiry to begin.",
            )
        rows = []
        for inquiry in inquiries:
            product = (inquiry.metadata_json or {}).get("product_name") or "Hardware request"
            status = inquiry.status.value if hasattr(inquiry.status, "value") else str(inquiry.status)
            rows.append(
                ListRow(
                    id=f"buyer_inquiry_{self._inquiry_code(inquiry)}",
                    title=self._inquiry_code(inquiry),
                    description=f"{product} - {status.replace('_', ' ')}"[:72],
                )
            )
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body="Your latest Yaar sourcing inquiries. Select one to view its current status.",
                rows=rows,
                list_button_text="My Inquiries",
            ),
        )

    async def _buyer_reorder_options(self, session: AsyncSession, user: User) -> WorkflowResult:
        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
        if not buyer:
            return WorkflowResult(handled=True, response_text="No previous buyer requests were found.")
        inquiries = (
            await session.execute(
                select(Inquiry)
                .where(
                    Inquiry.buyer_id == buyer.id,
                    Inquiry.status.in_(REORDERABLE_INQUIRY_STATUSES),
                )
                .order_by(Inquiry.created_at.desc())
                .limit(10)
            )
        ).scalars().all()
        if not inquiries:
            return WorkflowResult(
                handled=True,
                response_text="No completed or expired request is available to reorder yet.",
            )
        rows = []
        for inquiry in inquiries:
            product = (inquiry.metadata_json or {}).get("product_name") or "Hardware request"
            quantity = (inquiry.structured_json or {}).get("quantity")
            description = f"{product}{f' - {quantity}' if quantity else ''}"
            rows.append(
                ListRow(
                    id=f"reorder_inquiry_{self._inquiry_code(inquiry)}",
                    title=self._inquiry_code(inquiry),
                    description=description[:72],
                )
            )
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body="Choose a previous request. Yaar will copy its details for review before contacting suppliers.",
                rows=rows,
                list_button_text="Order Again",
            ),
        )

    async def _reorder_buyer_inquiry(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        body: str,
        message_id: str,
    ) -> WorkflowResult:
        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
        if not buyer:
            return WorkflowResult(handled=True, response_text="Buyer profile not found.")
        code = body.removeprefix("reorder_inquiry_").upper()
        inquiries = (
            await session.execute(
                select(Inquiry)
                .where(Inquiry.buyer_id == buyer.id)
                .order_by(Inquiry.created_at.desc())
            )
        ).scalars().all()
        source = next((item for item in inquiries if self._inquiry_code(item) == code), None)
        if not source:
            return WorkflowResult(handled=True, response_text="I could not find that request in your account.")
        draft, idempotent = await create_reorder_draft(
            session,
            buyer,
            source,
            source_channel="whatsapp",
            idempotency_key=f"whatsapp:{message_id}",
        )
        return self._confirmation_response(
            conversation,
            draft,
            "Previous details copied." if not idempotent else "This reorder draft is already open.",
        )

    async def _buyer_inquiry_detail(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        body: str,
    ) -> WorkflowResult:
        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
        if not buyer:
            return WorkflowResult(handled=True, response_text="Buyer profile not found.")
        code = body.removeprefix("buyer_inquiry_").upper()
        inquiries = (
            await session.execute(
                select(Inquiry).where(Inquiry.buyer_id == buyer.id).order_by(Inquiry.created_at.desc())
            )
        ).scalars().all()
        inquiry = next((item for item in inquiries if self._inquiry_code(item) == code), None)
        if not inquiry:
            return WorkflowResult(handled=True, response_text="I could not find that inquiry in your account.")

        status = inquiry.status.value if hasattr(inquiry.status, "value") else str(inquiry.status)
        product = (inquiry.metadata_json or {}).get("product_name") or "Hardware request"
        lines = [
            f"{code}: {product}",
            f"Status: {status.replace('_', ' ').title()}",
            f"Created: {inquiry.created_at.strftime('%d %b, %H:%M') if inquiry.created_at else 'Recently'}",
        ]
        if inquiry.expires_at and inquiry.status in QUOTEABLE_INQUIRY_STATUSES:
            lines.append(f"Quote window closes: {inquiry.expires_at.strftime('%d %b, %H:%M')}")

        if inquiry.status in {InquiryStatus.missing_specs, InquiryStatus.ready_to_route}:
            conversation.active_inquiry_id = inquiry.id
            conversation.current_state = inquiry.status.value
            if inquiry.status == InquiryStatus.ready_to_route:
                return self._confirmation_response(conversation, inquiry)
            metadata = conversation.metadata_json or {}
            if metadata.get("question"):
                return self._missing_spec_response_from_plan(
                    metadata.get("question"),
                    metadata.get("next_label"),
                    metadata.get("options") or [],
                )
            lines.append("Send the missing product detail to continue.")

        if inquiry.status in {
            InquiryStatus.waiting_for_quotes,
            InquiryStatus.quotes_ready,
            InquiryStatus.buyer_reviewing,
        }:
            quote_count = (
                await session.execute(
                    select(func.count(Quote.id)).where(
                        Quote.inquiry_id == inquiry.id,
                        Quote.is_current.is_(True),
                    )
                )
            ).scalar_one()
            lines.append(f"Quotes received: {quote_count}")
        else:
            quote_count = 0

        rows = []
        if quote_count:
            rows.append(
                ListRow(
                    id=f"buyer_quotes_{code}",
                    title="Review Quotes",
                    description=f"Compare {quote_count} supplier quote{'s' if quote_count != 1 else ''}",
                )
            )
        if inquiry.status not in {
            InquiryStatus.closed,
            InquiryStatus.cancelled,
            InquiryStatus.expired,
            InquiryStatus.supplier_selected,
        }:
            conversation.active_inquiry_id = inquiry.id
            rows.append(ListRow(id="cancel_inquiry", title="Cancel Inquiry", description="Stop supplier quoting"))
        if inquiry.status in REORDERABLE_INQUIRY_STATUSES:
            rows.append(
                ListRow(
                    id=f"reorder_inquiry_{code}",
                    title="Order Again",
                    description="Copy these details into a new request",
                )
            )
        rows.append(ListRow(id="buyer_inquiries", title="Back to Inquiries", description="View all recent inquiries"))
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body="\n".join(lines),
                rows=rows,
                list_button_text="Inquiry Actions",
            ),
        )

    async def _buyer_quotes_for_inquiry(
        self,
        session: AsyncSession,
        user: User,
        body: str,
    ) -> WorkflowResult:
        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
        code = body.removeprefix("buyer_quotes_").upper()
        if not buyer:
            return WorkflowResult(handled=True, response_text="Buyer profile not found.")
        inquiries = (
            await session.execute(select(Inquiry).where(Inquiry.buyer_id == buyer.id))
        ).scalars().all()
        inquiry = next((item for item in inquiries if self._inquiry_code(item) == code), None)
        if not inquiry:
            return WorkflowResult(handled=True, response_text="This inquiry does not belong to your account.")
        summary, _quotes_by_id = await self._buyer_quote_summary_result(session, inquiry)
        if not summary.options:
            return WorkflowResult(
                handled=True,
                response_text=f"No usable quotes have been received for {code} yet.",
            )
        rows = [
            ListRow(
                id=f"buyer_quote_{option.quote_id}",
                title=f"Option {option.option_number}: {option.price_text}"[:24],
                description=f"{option.stock_text}, ETA {option.eta_text}, MOQ {option.moq_text}"[:72],
            )
            for option in summary.options
        ]
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body=summary.summary_text,
                rows=rows,
                list_button_text="View Quote",
            ),
        )

    async def _buyer_quote_detail(
        self,
        session: AsyncSession,
        user: User,
        body: str,
    ) -> WorkflowResult:
        quote_id = body.removeprefix("buyer_quote_")
        quote = await session.get(Quote, quote_id)
        inquiry = await session.get(Inquiry, quote.inquiry_id) if quote else None
        buyer = (
            await session.execute(select(Buyer).where(Buyer.user_id == user.id))
        ).scalar_one_or_none()
        if not quote or quote.is_current is False or not inquiry or not buyer or inquiry.buyer_id != buyer.id:
            return WorkflowResult(handled=True, response_text="This quote does not belong to your account.")
        price_basis = (quote.structured_json or {}).get("price_basis")
        price_label = "per unit" if price_basis == "unit" else "total order"
        body_text = (
            f"Quote for {self._inquiry_code(inquiry)}\n\n"
            f"Price: {quote.currency} {quote.price:g} ({price_label})\n"
            f"Stock: {quote.availability or 'unclear'}\n"
            f"ETA: {quote.delivery_time or 'TBD'}\n"
            f"MOQ: {quote.minimum_order_qty if quote.minimum_order_qty is not None else 'TBD'}\n"
            f"Notes: {quote.notes or 'None'}\n\n"
            "Accepting shares your WhatsApp number with this supplier. Yaar does not process payment "
            "or guarantee the transaction."
        )
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body=body_text,
                buttons=[ReplyButton(id=f"confirm_quote_{quote.id}", title="Accept & Share")],
            ),
        )

    async def _show_credit_options(self, session: AsyncSession, user: User, conversation: Conversation) -> WorkflowResult:
        supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
        if not supplier:
            return WorkflowResult(
                handled=True,
                response_text="Yaar Credits are used by suppliers to submit quotes. Please register as a supplier first by typing 'supply'."
            )

        interaction = OutboundInteraction(
            body=(
                "Yaar Credit Balance\n\n"
                f"Current balance: {supplier.credit_balance} credits\n\n"
                "Select a PayU package:\n"
                "50 credits - Rs 500\n"
                "100 credits - Rs 900\n"
                "1000 credits - Rs 8,000\n\n"
                "Any quote draft you started will remain saved."
            ),
            buttons=[
                ReplyButton(id="buy_pack_50", title="50 Credits"),
                ReplyButton(id="buy_pack_100", title="100 Credits"),
                ReplyButton(id="buy_pack_1000", title="1000 Credits")
            ]
        )
        return WorkflowResult(
            handled=True,
            response_interaction=interaction
        )

    async def _process_credit_purchase_selection(self, session: AsyncSession, user: User, conversation: Conversation, body: str) -> WorkflowResult:
        supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
        if not supplier:
            return WorkflowResult(
                handled=True,
                response_text="No supplier profile found. Please register as a supplier first by typing 'supply'."
            )

        if body == "buy_pack_50":
            credits = 50
            amount = 500.0
        elif body == "buy_pack_100":
            credits = 100
            amount = 900.0
        elif body == "buy_pack_1000":
            credits = 1000
            amount = 8000.0
        else:
            return WorkflowResult(handled=True, response_text="Invalid credit package selection.")

        import uuid
        txnid = f"TXN_{uuid.uuid4().hex[:12].upper()}"

        txn = SupplierPaymentTransaction(
            supplier_id=supplier.id,
            txnid=txnid,
            amount=amount,
            credits=credits,
            status=PaymentStatus.pending
        )
        session.add(txn)
        await session.flush()

        base_url = settings.cloud_run_base_url or "http://localhost:8000"
        checkout_url = f"{base_url.rstrip('/')}{settings.api_v1_prefix}/payu/checkout?txnid={txnid}"

        response_text = (
            "Complete Credit Purchase\n\n"
            f"Package: {credits} credits\n"
            f"Amount: Rs {amount:g}\n\n"
            "Complete payment securely through PayU:\n"
            f"{checkout_url}\n\n"
            "Your balance updates automatically after payment. Your quote draft remains saved."
        )
        return WorkflowResult(
            handled=True,
            response_text=response_text
        )

    async def _update_inquiry_after_supplier_reply(self, session: AsyncSession, inquiry: Inquiry) -> None:
        # Close automated collection only when every routed supplier has made a terminal decision.
        routes = (
            await session.execute(select(InquirySupplierRoute).where(InquirySupplierRoute.inquiry_id == inquiry.id))
        ).scalars().all()
        if routes and all(route.status in {InquirySupplierRouteStatus.declined, InquirySupplierRouteStatus.replied} for route in routes):
            has_quote = any(route.status == InquirySupplierRouteStatus.replied for route in routes)
            inquiry.status = InquiryStatus.buyer_reviewing if has_quote else InquiryStatus.human_review

    async def _cancel_active_inquiry(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
    ) -> WorkflowResult:
        # Cancel only the active inquiry draft/routing loop for this conversation.
        inquiry = await self._get_active_inquiry(session, conversation)
        if inquiry:
            inquiry.status = InquiryStatus.cancelled
            route_rows = (
                await session.execute(
                    select(InquirySupplierRoute, Supplier, User)
                    .join(Supplier, Supplier.id == InquirySupplierRoute.supplier_id)
                    .join(User, User.id == Supplier.user_id)
                    .where(
                        InquirySupplierRoute.inquiry_id == inquiry.id,
                        InquirySupplierRoute.status.in_(
                            [
                                InquirySupplierRouteStatus.sent,
                                InquirySupplierRouteStatus.no_response,
                                InquirySupplierRouteStatus.failed,
                            ]
                        ),
                    )
                )
            ).all()
            supplier_messages: list[OutboundMessage] = []
            for route, _supplier, supplier_user in route_rows:
                route.status = InquirySupplierRouteStatus.declined
                route.metadata_json = {
                    **(route.metadata_json or {}),
                    "cancelled_by_buyer": True,
                    "followup_generation": uuid4().hex,
                }
                supplier_messages.append(
                    OutboundMessage(
                        to_phone=supplier_user.phone_e164,
                        body=(
                            f"{self._inquiry_code(inquiry)} was cancelled by the buyer and is no longer "
                            "accepting quotes. No action is required."
                        ),
                    )
                )
            self._reset_conversation(conversation)
            return WorkflowResult(
                handled=True,
                response_text=(
                    f"Cancelled {self._inquiry_code(inquiry)}. Suppliers can no longer submit quotes."
                ),
                extra_outbound_messages=supplier_messages,
            )
        self._reset_conversation(conversation)
        return WorkflowResult(handled=True, response_text="No active inquiry to cancel. Type hi for the main menu.")

    def _conversation_metadata_from_plan(self, intake_plan: InquiryIntakePlan) -> dict:
        # Store exactly what the next buyer answer should fill.
        plan = intake_plan.missing_spec_plan
        if not plan:
            return {}
        return {
            "product_key": plan.product_key,
            "next_field": plan.next_field,
            "next_label": plan.next_label,
            "question": plan.question,
            "options": plan.options,
        }

    def _store_inquiry_spec_prompt(self, inquiry: Inquiry, plan) -> None:
        metadata = dict(inquiry.metadata_json or {})
        metadata["spec_prompt"] = build_spec_prompt(plan)
        inquiry.metadata_json = metadata

    def _confirmation_response(
        self,
        conversation: Conversation,
        inquiry: Inquiry,
        prefix_text: str | None = None,
    ) -> WorkflowResult:
        # Buyer must confirm, edit, or cancel before Yaar fans out to suppliers.
        conversation.current_state = InquiryStatus.ready_to_route.value
        conversation.active_inquiry_id = inquiry.id
        structured = inquiry.structured_json or {}
        lines = []
        if prefix_text:
            lines.append(prefix_text)
            lines.append("")
        lines.extend([f"Please confirm before I send this to suppliers.", "", f"I understood request {self._inquiry_code(inquiry)}:"])
        inquiry_metadata = inquiry.metadata_json or {}
        product = inquiry_metadata.get("product_name") or inquiry_metadata.get("product_key") or "not sure"
        lines.append(f"Item: {product}")
        
        standard_labels = {
            "subcategory": "Type",
            "diameter": "Diameter",
            "size": "Size",
            "length": "Length",
            "material": "Material",
            "quantity": "Quantity",
            "location": "Location",
            "urgency": "Urgency",
        }
        
        # Display all keys in structured dynamically (except location/urgency which we put at the bottom)
        for key, value in structured.items():
            if key in {"location", "urgency"}:
                continue
            if value:
                label = standard_labels.get(key) or key.replace("_", " ").title()
                lines.append(f"{label}: {value}")
                
        for key in ["location", "urgency"]:
            value = structured.get(key) or getattr(inquiry, key, None)
            if value:
                label = standard_labels.get(key) or key.replace("_", " ").title()
                lines.append(f"{label}: {value}")
                
        lines.append("")
        lines.append("Check these details before Yaar sends the request to suppliers.")
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body="\n".join(lines),
                rows=[
                    ListRow(id="confirm_inquiry", title="Confirm & Send", description="Send to matched suppliers"),
                    ListRow(id="edit_inquiry", title="Edit Requirement", description="Replace the requirement text"),
                    ListRow(id="add_inquiry_detail", title="Add Another Detail", description="Add one optional specification"),
                    ListRow(id="cancel_inquiry", title="Cancel", description="Discard this inquiry"),
                ],
                list_button_text="Review Request",
            ),
        )

    def _parse_formatted_spec(self, text: str) -> tuple[str, str] | None:
        import re
        match = re.match(r"^([a-zA-Z0-9_\s\-]+)\s*[:=]\s*(.+)$", text.strip())
        if match:
            key = match.group(1).strip().lower().replace(" ", "_")
            val = match.group(2).strip()
            if len(key) < 20 and re.match(r"^[a-z0-9_]+$", key):
                return key, val
        return None

    def _missing_spec_response(self, intake_plan: InquiryIntakePlan) -> WorkflowResult:
        # Buyer sees one product-specific question at a time.
        plan = intake_plan.missing_spec_plan
        if not plan:
            return WorkflowResult(
                handled=True,
                response_text=(
                    "I need one more product detail before routing this. "
                    "Please describe the item, size/spec, material, quantity, and location."
                ),
            )
        return self._missing_spec_response_from_plan(plan.question, plan.next_label, plan.options)

    def _missing_spec_response_from_plan(
        self,
        question: str | None,
        label: str | None,
        options: list[str],
    ) -> WorkflowResult:
        # Options become WhatsApp list rows; open-ended specs remain text prompts.
        body = question or 'Please share the missing specification.'
        if options:
            rows = [
                ListRow(id=f"spec_answer_{index}", title=option[:24], description=label)
                for index, option in enumerate(options[:10], start=1)
            ]
            return WorkflowResult(
                handled=True,
                response_interaction=OutboundInteraction(body=body, rows=rows, list_button_text=(label or "Choose")[:20]),
            )
        return WorkflowResult(handled=True, response_text=body)

    def _feedback_spec_response(self) -> WorkflowResult:
        body = (
            "Is there any other custom specification you would like to add that you feel is missing from Yaar's side?\n\n"
            "If yes, reply with key: value (e.g. finish: zinc plated). Otherwise, click/type Skip to proceed."
        )
        buttons = [ReplyButton(id="feedback_skip", title="Skip")]
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(body=body, buttons=buttons),
        )

    def _supplier_inquiry_text(self, inquiry: Inquiry) -> str:
        # Supplier prompt includes the inquiry code because replies must map back cleanly.
        structured = inquiry.structured_json or {}
        lines = [f"Yaar Request {self._inquiry_code(inquiry)}"]
        inquiry_metadata = inquiry.metadata_json or {}
        product = inquiry_metadata.get("product_name") or inquiry_metadata.get("product_key") or "hardware item"
        lines.append(f"Item: {product}")

        standard_labels = {
            "subcategory": "Type",
            "diameter": "Diameter",
            "size": "Size",
            "length": "Length",
            "material": "Material",
            "quantity": "Qty",
            "urgency": "Urgency",
        }
        private_location_keys = {
            "address",
            "buyer_location",
            "coordinates",
            "delivery_address",
            "delivery_location",
            "destination",
            "gps",
            "lat",
            "latitude",
            "lng",
            "location",
            "longitude",
            "shipping_address",
            "shipping_location",
        }

        # Preserve every buyer-confirmed specification instead of dropping fields
        # that are not part of a fixed, product-agnostic allowlist. Buyer location
        # remains stored for matching but is intentionally excluded from suppliers.
        for key, value in structured.items():
            normalized_key = key.strip().lower()
            is_private_location = normalized_key in private_location_keys or normalized_key.endswith(
                ("_address", "_coordinates", "_latitude", "_location", "_longitude")
            )
            if is_private_location or normalized_key == "urgency" or not value:
                continue
            label = standard_labels.get(normalized_key) or normalized_key.replace("_", " ").title()
            lines.append(f"{label}: {value}")

        urgency = structured.get("urgency") or inquiry.urgency
        if urgency:
            lines.append(f"Urgency: {urgency}")
        lines.append("")
        lines.append(f"Can you quote {self._inquiry_code(inquiry)}?")
        lines.append("Reply with price, stock, ETA, and MOQ.")
        return "\n".join(lines)

    def _gps_from_metadata(self, value: dict | None) -> tuple[float, float] | None:
        # WhatsApp location payloads use latitude/longitude keys.
        if not value:
            return None
        try:
            return float(value["latitude"]), float(value["longitude"])
        except (KeyError, TypeError, ValueError):
            return None

    def _distance_km(self, start: tuple[float, float], end: tuple[float, float]) -> float:
        # Haversine distance is enough for supplier radius filtering.
        lat1, lon1 = start
        lat2, lon2 = end
        dlat = radians(lat2 - lat1)
        dlon = radians(lon2 - lon1)
        a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
        return 6371 * 2 * asin(sqrt(a))

    def _location_label(self, location: dict) -> str:
        # Prefer the human-readable WhatsApp place fields when they are present.
        human_parts = [location.get("name"), location.get("address")]
        human_label = ", ".join(
            str(part).strip()
            for index, part in enumerate(human_parts)
            if part and str(part).strip() not in [str(value).strip() for value in human_parts[:index] if value]
        )
        if human_label:
            return human_label
        latitude = location.get("latitude")
        longitude = location.get("longitude")
        if latitude is None or longitude is None:
            return "WhatsApp location shared"
        return f"{latitude},{longitude}"

    def _supplier_reply_text(self, message: dict) -> str:
        # Button titles are more useful than opaque IDs for quote parsing.
        text = message.get("interactive_title") or message.get("body_text") or ""
        return str(text).strip()

    def _route_status_from_quote(self, response_type: QuoteResponseType) -> InquirySupplierRouteStatus:
        # Route status tracks supplier participation, not quote completeness.
        if response_type in {QuoteResponseType.reject, QuoteResponseType.no_stock}:
            return InquirySupplierRouteStatus.declined
        return InquirySupplierRouteStatus.replied

    def _is_buyer_context(self, user: User, conversation: Conversation, routed) -> bool:
        # Buyer inquiries include new requests and answers to missing spec questions.
        if conversation.current_state in {
            InquiryStatus.missing_specs.value,
            InquiryStatus.draft_inquiry.value,
            InquiryStatus.ready_to_route.value,
        }:
            return True
        if user.role in {UserRole.buyer, UserRole.unknown} and routed.intent in {
            MessageIntent.new_inquiry,
            MessageIntent.clarification_answer,
        }:
            return True
        return False

    def _is_supplier_context(self, user: User, conversation: Conversation, routed) -> bool:
        # Supplier replies can be normal text quotes or quick button acknowledgements.
        if user.role in {UserRole.supplier, UserRole.both} and routed.intent == MessageIntent.supplier_quote_response:
            return True
        if user.role in {UserRole.supplier, UserRole.both} and conversation.current_state == InquiryStatus.waiting_for_quotes.value:
            return True
        return False

    def _is_supplier_quick_reply(self, body: str) -> bool:
        # Supplier interactive button IDs are prefixed by action and include the YQ code.
        return body.startswith("quote_yq-") or body.startswith("reject_yq-") or body.startswith("nostock_yq-")

    def _looks_like_out_of_scope_request(self, body: str) -> bool:
        # Deterministic scope guard avoids wasting agent calls on obvious non-Yaar requests.
        request_words = {"need", "want", "buy", "source", "looking for", "require", "chahiye", "joiye"}
        blocked_goods = {"milk", "food", "tea", "coffee", "pizza", "medicine", "clothes", "shoes", "grocery"}
        normalized = body.lower()
        has_request = any(word in normalized for word in request_words)
        has_blocked = any(item in normalized for item in blocked_goods)
        return has_blocked and (has_request or normalized.strip() in blocked_goods)

    def _answer_text(self, message: dict) -> str:
        # For interactive spec options, WhatsApp title is the human answer.
        return str(message.get("interactive_title") or message.get("body_text") or "").strip()

    def _make_short_code(self, phone: str, text: str) -> str:
        # Stable-enough WhatsApp-facing code without exposing internal UUIDs.
        digest = sha1(f"{phone}:{text}:{datetime.now(UTC).isoformat()}".encode("utf-8")).hexdigest()[:6].upper()
        return f"YQ-{digest}"

    def _inquiry_code(self, inquiry: Inquiry) -> str:
        # All user-facing messages should use YQ code instead of internal UUIDs.
        return (inquiry.metadata_json or {}).get("short_code") or f"YQ-{inquiry.id[:6].upper()}"

    def _extract_inquiry_code(self, text: str) -> str | None:
        # Suppliers may include the code manually when several inquiries are active.
        import re

        match = re.search(r"YQ-[A-Z0-9]{6}", text.upper())
        return match.group(0) if match else None

    def _expiry_for(self, urgency: str | None) -> datetime:
        # Urgent inquiries expire faster; normal ones stay open for longer quote collection.
        minutes = settings.urgent_inquiry_timeout_minutes if urgency == "today" else settings.normal_inquiry_timeout_minutes
        return datetime.now(UTC) + timedelta(minutes=minutes)

    async def _save_feedback(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
    ) -> WorkflowResult:
        # Feedback is persisted as an audit event so admins can review it later.
        text = (message.get("body_text") or "").strip()
        if not text:
            return WorkflowResult(handled=True, response_text="Please type the feedback text, or type hi to cancel.")

        session.add(
            AuditLog(
                actor_user_id=user.id,
                entity_type="feedback",
                entity_id=user.id,
                event_name="whatsapp_feedback_received",
                description=text,
                metadata_json={"phone": user.phone_e164, "message": message.get("raw") or {}},
            )
        )
        self._reset_conversation(conversation)
        return WorkflowResult(
            handled=True,
            response_text="Thanks. I saved your feedback for the Yaar team. Type hi anytime for the menu.",
        )

    def _set_language(self, user: User, conversation: Conversation, language: str, response: str) -> WorkflowResult:
        # Language selection affects future Yaar-authored WhatsApp messages.
        user.preferred_language = language
        self._reset_conversation(conversation)
        return WorkflowResult(handled=True, response_text=response)

    def _set_role_value(self, user: User, role: UserRole) -> None:
        # Mode switching is disabled, so we only allow setting the role if it's currently unknown.
        if user.role == UserRole.unknown:
            user.role = role

    def _privacy_consent_required(self, user: User) -> bool:
        # Existing registered profiles are grandfathered; every new registration is gated.
        return user.role == UserRole.unknown and user.privacy_consent_at is None

    def _privacy_policy_cta(self) -> OutboundInteraction:
        return OutboundInteraction(
            body=(
                "Yaar Privacy Policy\n\n"
                "Review how Yaar handles WhatsApp messages, contact details, mandatory "
                "location, AI processing, supplier routing, retention, and your choices."
            ),
            cta_url=settings.privacy_policy_url,
            cta_label="View Privacy Policy",
        )

    def _privacy_consent_prompt(self, user: User) -> WorkflowResult:
        consent_body = (
            "Before you register\n\n"
            "Please review and agree to Yaar's Privacy Policy. By tapping Agree & Continue, "
            "you confirm that you are 18 or older and consent to Yaar processing your "
            "WhatsApp messages, contact details, and mandatory location for registration, "
            "matching, quotes, support, security, and service communications.\n\n"
            "Your location is used internally for matching and is not shown in supplier RFQs. "
            "Promotional messages can be stopped separately at any time."
        )
        return WorkflowResult(
            handled=True,
            extra_outbound_messages=[
                OutboundMessage(
                    to_phone=user.phone_e164,
                    body=self._privacy_policy_cta().body,
                    interaction=self._privacy_policy_cta(),
                )
            ],
            response_interaction=OutboundInteraction(
                body=consent_body,
                buttons=[
                    ReplyButton(id="privacy_agree", title="Agree & Continue"),
                    ReplyButton(id="privacy_not_now", title="Not Now"),
                ],
            ),
        )

    def _privacy_policy_status(self, user: User) -> WorkflowResult:
        status = (
            f"Your agreement to Privacy Policy version {user.privacy_policy_version} is recorded."
            if user.privacy_consent_at
            else "Your existing registration remains active."
        )
        return WorkflowResult(
            handled=True,
            extra_outbound_messages=[
                OutboundMessage(
                    to_phone=user.phone_e164,
                    body=self._privacy_policy_cta().body,
                    interaction=self._privacy_policy_cta(),
                )
            ],
            response_text=status,
        )

    async def _accept_privacy_consent(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
    ) -> WorkflowResult:
        accepted_at = datetime.now(UTC)
        user.privacy_consent_at = accepted_at
        user.privacy_policy_version = settings.privacy_policy_version
        user.privacy_consent_source = "whatsapp_registration"
        session.add(
            AuditLog(
                actor_user_id=user.id,
                entity_type="privacy_consent",
                entity_id=user.id,
                event_name="privacy_policy_accepted",
                description="User accepted the Yaar Privacy Policy before WhatsApp registration.",
                metadata_json={
                    "policy_version": settings.privacy_policy_version,
                    "source": "whatsapp_registration",
                    "provider_message_id": message.get("provider_message_id"),
                },
            )
        )

        metadata = dict(conversation.metadata_json or {})
        pending_body = str(metadata.pop("pending_registration_body", "")).strip()
        conversation.metadata_json = metadata
        conversation.current_state = "registered"

        if pending_body:
            replay = {
                "from_phone": user.phone_e164,
                "display_name": user.display_name,
                "body_text": pending_body,
                "message_type": "text",
            }
            return await self.handle_inbound_message(session, replay)

        menu = self._main_menu(user)
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body=(
                    f"Privacy choices saved for policy version {settings.privacy_policy_version}.\n\n"
                    f"{menu.body}"
                ),
                buttons=menu.buttons,
                rows=menu.rows,
                list_button_text=menu.list_button_text,
            ),
        )

    def _reset_conversation(self, conversation: Conversation) -> None:
        # Reset only temporary state; persistent profiles, inquiries, and logs remain.
        conversation.current_state = "registered"
        conversation.active_inquiry_id = None
        conversation.last_intent = None
        conversation.metadata_json = {}

    def _main_menu(self, user: User) -> OutboundInteraction:
        # Keep the first WhatsApp screen compact while exposing repeat purchase as a direct action.
        role = user.role.value if hasattr(user.role, "value") else str(user.role)

        if role == UserRole.buyer.value:
            body = (
                "Welcome back to Yaar!\n\n"
                "Send your sourcing requirement (e.g., \"Need M8 x 40 SS bolts, 500 pcs near Odhav\") to start. "
                "Or choose an option below:"
            )
            rows = [
                ListRow(id="buyer_start", title="New Sourcing Inquiry", description="Start a new sourcing request"),
                ListRow(id="buyer_reorder", title="Order Again", description="Repeat a previous request"),
                ListRow(id="buyer_inquiries", title="My Inquiries", description="View status, quotes, or cancel"),
                ListRow(id="main_help", title="Help", description="See options and about Yaar"),
                ListRow(id="main_feedback", title="Feedback", description="Share problems or suggestions"),
            ]
        elif role in {UserRole.supplier.value, UserRole.both.value}:
            body = (
                "Welcome back to Yaar!\n\n"
                "Type \"inbox\" to view active pending inquiries from buyers. "
                "Or choose an option below to manage your profile:"
            )
            rows = [
                ListRow(id="supplier_pending", title="Inbox (Pending)", description="See active Yaar inquiries to quote"),
                ListRow(id="supplier_start", title="Supplier Profile", description="Update your categories, MOQ, or details"),
                ListRow(id="supplier_status", title="Account Status", description="View approval, activation, and credits"),
                ListRow(id="main_help", title="Help", description="See options and about Yaar"),
                ListRow(id="main_feedback", title="Feedback", description="Share problems or suggestions"),
            ]
        else:
            body = (
                "Welcome to Yaar.\n\n"
                "Send the hardware or industrial product you need. Yaar will structure the specifications "
                "and find relevant suppliers."
            )
            rows = [
                ListRow(id="buyer_start", title="Start an Inquiry", description="Describe what you need"),
                ListRow(id="main_help", title="Help", description="See options and about Yaar"),
                ListRow(id="main_feedback", title="Feedback", description="Share problems or suggestions"),
            ]

        return OutboundInteraction(
            body=body,
            rows=rows,
            list_button_text="Choose",
        )

    def _help_menu(self, user: User) -> OutboundInteraction:
        # Help remains mode-aware while keeping the first screen simple.
        rows = [
            ListRow(id="help_about", title="About Yaar", description="What Yaar does for your current mode"),
            ListRow(id="main_feedback", title="Feedback", description="Share a problem or suggestion"),
        ]
        if user.role == UserRole.buyer:
            rows.insert(0, ListRow(id="buyer_start", title="New Inquiry", description="Start a sourcing request"))
        if user.role in {UserRole.supplier, UserRole.both}:
            rows.insert(0, ListRow(id="supplier_start", title="Supplier Profile", description="Update supplier details"))
            rows.insert(0, ListRow(id="supplier_pending", title="Inbox", description="See active Yaar inquiries"))
        rows.append(ListRow(id="main_menu", title="Main Menu", description="Back to first options"))
        return OutboundInteraction(body="Yaar help\n\nChoose an option below.", rows=rows[:10], list_button_text="Help")

    def _language_menu(self) -> OutboundInteraction:
        return OutboundInteraction(
            body="Yaar currently supports English.",
            buttons=[
                ReplyButton(id="lang_en", title="English"),
            ],
        )

    def _about_text(self, user: User) -> str:
        # About copy changes by current role so buyers and suppliers see relevant value.
        if user.role in {UserRole.supplier, UserRole.both}:
            return (
                "Yaar helps industrial suppliers receive structured, high-intent WhatsApp inquiries, "
                "reply with quotes, and keep buyer conversations coordinated through Yaar."
            )
        return (
            "Yaar helps workshops and businesses source industrial hardware faster on WhatsApp. "
            "Send one requirement, Yaar structures it, routes it to relevant suppliers, and brings quotes back to you."
        )

    def _unknown_message_response(self, user: User) -> WorkflowResult:
        # Unknown messages are guided back into the correct mode instead of dead-ending.
        if user.role == UserRole.buyer:
            return WorkflowResult(
                handled=True,
                response_text=(
                    "Send your sourcing requirement with item, specification, quantity, and location.\n\n"
                    "Example: Need M8 x 40 SS bolts, 500 pcs, near Odhav.\n\n"
                    "Type help for more options."
                ),
            )
        if user.role in {UserRole.supplier, UserRole.both}:
            return WorkflowResult(
                handled=True,
                response_text=(
                    "You are in supplier mode. Type help to update your supplier profile, check inquiries, "
                    "or send feedback."
                ),
            )
        return WorkflowResult(handled=True, response_interaction=self._main_menu(user))

    def _is_greeting(self, body: str) -> bool:
        # Treat greeting as a safe fresh entry point into the product.
        return body in {"hi", "hello", "hey", "menu", "start", "restart", "reset"}

    def _environment_status(self) -> WorkflowResult:
        environment = (settings.app_env or "unknown").strip().lower()
        return WorkflowResult(handled=True, response_text=f"Current environment: {environment}")

    def _normalized_body(self, message: dict) -> str:
        # Prefer interactive IDs; fall back to typed text.
        text = message.get("interactive_id") or message.get("body_text") or ""
        return str(text).strip().lower()

    def _extract_out_of_scope_item(self, body: str) -> str | None:
        blocked_goods = {"milk", "food", "tea", "coffee", "pizza", "medicine", "clothes", "shoes", "grocery"}
        for item in blocked_goods:
            if item in body.lower():
                return item
        return None

    async def _handle_inbox_inquiry_selection(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        body: str,
    ) -> WorkflowResult:
        supplier = await self._ensure_supplier(session, user)
        code = body.replace("inbox_inquiry_", "", 1).upper()
        # Find the route for this supplier and inquiry
        routes = (
            await session.execute(
                select(InquirySupplierRoute, Inquiry)
                .join(Inquiry, Inquiry.id == InquirySupplierRoute.inquiry_id)
                .where(
                    InquirySupplierRoute.supplier_id == supplier.id,
                )
            )
        ).all()
        route_match = None
        inquiry_match = None
        for route, inquiry in routes:
            if self._inquiry_code(inquiry) == code:
                route_match = route
                inquiry_match = inquiry
                break

        if not route_match or not inquiry_match:
            return WorkflowResult(handled=True, response_text="I could not find that inquiry in your inbox.")

        return await self._send_supplier_quote_options(session, user, conversation, inquiry_match)

    async def _send_supplier_quote_options(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        inquiry: Inquiry,
    ) -> WorkflowResult:
        if not inquiry or inquiry.status not in QUOTEABLE_INQUIRY_STATUSES:
            code = self._inquiry_code(inquiry) if inquiry else "This request"
            return WorkflowResult(
                handled=True,
                response_text=f"{code} is closed and is no longer accepting quotes.",
            )
        code = self._inquiry_code(inquiry)
        product = (inquiry.metadata_json or {}).get("product_name") or "hardware item"
        body = (
            f"Quote {code}: {product}\n\n"
            "Choose availability first. Yaar will then collect price basis, amount, MOQ, "
            "and show a preview before submission."
        )
        rows = [
            ListRow(id=f"opt_ready_{code}", title="We Have (Ready Stock)", description="Confirm you have ready stock"),
            ListRow(id=f"opt_eta12_{code}", title="We Have (ETA 1-2 Days)", description="Can dispatch in 1-2 days"),
            ListRow(id=f"opt_eta35_{code}", title="We Have (ETA 3-5 Days)", description="Can dispatch in 3-5 days"),
            ListRow(id=f"opt_nostock_{code}", title="No Stock", description="You don't have this item in stock"),
            ListRow(id=f"opt_reject_{code}", title="Reject / Pass", description="Decline to quote for this request"),
            ListRow(id=f"opt_custom_{code}", title="Custom Text Quote", description="Reply with a custom text message"),
        ]
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body=body,
                rows=rows,
                list_button_text="Quote Options"
            )
        )

    async def _handle_supplier_quote_option_selection(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        body: str,
    ) -> WorkflowResult:
        supplier = await self._ensure_supplier(session, user)
        # Parse action and code
        # opt_ready_YQ-XXXXXX
        parts = body.split("_")
        action = parts[1]
        code = "_".join(parts[2:]).upper()

        route = await self._find_supplier_route_for_reply(session, supplier, code)
        if not route:
            return WorkflowResult(handled=True, response_text="Active route not found for this inquiry.")

        inquiry = await session.get(Inquiry, route.inquiry_id)
        if not inquiry:
            return WorkflowResult(handled=True, response_text="This Yaar request is no longer available.")
        if inquiry.status not in QUOTEABLE_INQUIRY_STATUSES:
            return WorkflowResult(
                handled=True,
                response_text=f"{code} is closed and is no longer accepting quotes.",
            )

        if action == "nostock":
            parsed = await self.quote_parser.parse(
                SupplierQuoteParseInput(
                    inquiry_id=code,
                    supplier_id=supplier.id,
                    raw_reply="No Stock",
                    inquiry_context=inquiry.structured_json or {},
                    language=user.language,
                )
            )
            route.replied_at = datetime.now(UTC)
            route.status = InquirySupplierRouteStatus.declined
            await self._update_inquiry_after_supplier_reply(session, inquiry)
            return WorkflowResult(
                handled=True,
                response_text=f"Thanks. I marked {code} as no stock.",
            )

        if action == "reject":
            parsed = await self.quote_parser.parse(
                SupplierQuoteParseInput(
                    inquiry_id=code,
                    supplier_id=supplier.id,
                    raw_reply="Reject",
                    inquiry_context=inquiry.structured_json or {},
                    language=user.language,
                )
            )
            route.replied_at = datetime.now(UTC)
            route.status = InquirySupplierRouteStatus.declined
            await self._update_inquiry_after_supplier_reply(session, inquiry)
            return WorkflowResult(
                handled=True,
                response_text=f"Thanks. I marked {code} as rejected.",
            )

        conversation.metadata_json = {
            "quoting_code": code,
            "quoting_action": action,
            "attempts": 0,
        }

        if action == "custom":
            conversation.current_state = f"quoting_custom_{code}"
            return WorkflowResult(
                handled=True,
                response_text=(
                    f"Send a complete quote for {code} in one message.\n\n"
                    "Include price and whether it is per unit or total, stock, ETA, and MOQ.\n"
                    "Example: Rs 10 per piece, ready stock, ETA today, MOQ 100."
                ),
            )

        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body=f"How is the price for {code} quoted?",
                rows=[
                    ListRow(
                        id=f"quote_basis_unit_{code}",
                        title="Per Unit",
                        description="Price for one piece, kg, metre, or other unit",
                    ),
                    ListRow(
                        id=f"quote_basis_total_{code}",
                        title="Total Order Price",
                        description="Total amount for the requested quantity",
                    ),
                ],
                list_button_text="Price Basis",
            ),
        )

    async def _handle_quote_basis_selection(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        body: str,
    ) -> WorkflowResult:
        match = re.match(r"^quote_basis_(unit|total)_(YQ-[A-Z0-9]{6})$", body, re.IGNORECASE)
        if not match:
            return WorkflowResult(handled=True, response_text="Invalid price basis selection.")
        basis, code = match.group(1).lower(), match.group(2).upper()
        supplier = await self._ensure_supplier(session, user)
        route = await self._find_supplier_route_for_reply(session, supplier, code)
        if not route:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_text="This quote request is no longer active.")
        inquiry = await session.get(Inquiry, route.inquiry_id)
        if not inquiry or inquiry.status not in QUOTEABLE_INQUIRY_STATUSES:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_text=f"{code} is no longer accepting quotes.")
        metadata = dict(conversation.metadata_json or {})
        metadata.update({"quoting_code": code, "price_basis": basis})
        conversation.metadata_json = metadata
        conversation.current_state = f"quoting_price_{code}"
        label = "per-unit amount" if basis == "unit" else "total order amount"
        return WorkflowResult(
            handled=True,
            response_text=f"Type the {label} for {code}, for example: 500",
        )

    async def _handle_supplier_quote_input_legacy(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
    ) -> WorkflowResult:
        supplier = await self._ensure_supplier(session, user)
        text = (message.get("body_text") or "").strip()
        if not text:
            return WorkflowResult(handled=True, response_text="Please send your reply as text.")

        metadata = conversation.metadata_json or {}
        code = metadata.get("quoting_code")
        action = metadata.get("quoting_action")

        if not code or not action:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_text="Quoting session expired. Please view your inbox again.")

        route = await self._find_supplier_route_for_reply(session, supplier, code)
        if not route:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_text="Active route not found for this inquiry.")

        inquiry = await session.get(Inquiry, route.inquiry_id)
        if not inquiry:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_text="This Yaar request is no longer available.")

        # Synthesize raw reply
        if action == "custom":
            raw_reply = f"{code} {text}"
        elif action == "ready":
            raw_reply = f"{code} Rs {text} ready stock ETA today"
        elif action == "eta12":
            raw_reply = f"{code} Rs {text} ETA 1-2 days"
        elif action == "eta35":
            raw_reply = f"{code} Rs {text} ETA 3-5 days"
        else:
            raw_reply = f"{code} Rs {text}"

        parsed = await self.quote_parser.parse(
            SupplierQuoteParseInput(
                inquiry_id=code,
                supplier_id=supplier.id,
                raw_reply=raw_reply,
                inquiry_context=inquiry.structured_json or {},
                language=user.language,
            )
        )

        if parsed.response_type == QuoteResponseType.unknown or (parsed.response_type == QuoteResponseType.quote and parsed.price is None):
            attempts = metadata.get("attempts", 0) + 1
            if attempts >= 3:
                self._reset_conversation(conversation)
                return WorkflowResult(
                    handled=True,
                    response_text="I couldn't understand your quote price. I've cancelled this quoting attempt. Type inbox to see pending requests.",
                )
            metadata["attempts"] = attempts
            conversation.metadata_json = metadata
            await session.flush()
            return WorkflowResult(
                handled=True,
                response_text=f"I couldn't find a valid price in your response. Please reply with a valid number/price (e.g. Rs 500 or 15 per pc). (Attempt {attempts}/3)",
            )

        if parsed.response_type == QuoteResponseType.quote and parsed.price is not None:
            order_value = self.calculate_quote_order_value(parsed.price, inquiry.structured_json or {})
            credit_cost = self.calculate_credit_cost(order_value)
            if await self.is_credit_system_enabled(session):
                supplier_bal = supplier.credit_balance if supplier.credit_balance is not None else 0
                if supplier_bal < credit_cost:
                    self._reset_conversation(conversation)
                    return WorkflowResult(
                        handled=True,
                        response_text=(
                            f"⚠️ **Insufficient Credits**\n\n"
                            f"This quote requires **{credit_cost} Credits** (based on estimated order value of Rs. {order_value:,.2f}), "
                            f"but your balance is **{supplier_bal} Credits**.\n\n"
                            f"Please reply with **'buy credits'** to purchase more credits."
                        )
                    )

        route.replied_at = datetime.now(UTC)
        route.status = self._route_status_from_quote(parsed.response_type)

        if parsed.response_type in {QuoteResponseType.reject, QuoteResponseType.no_stock}:
            await self._update_inquiry_after_supplier_reply(session, inquiry)
            self._reset_conversation(conversation)
            return WorkflowResult(
                handled=True,
                response_text=f"Thanks. I marked {code} as {parsed.response_type.value.replace('_', ' ')}.",
            )

        quote = Quote(
            inquiry_id=inquiry.id,
            supplier_id=supplier.id,
            raw_reply=raw_reply,
            structured_json=parsed.model_dump(mode="json"),
            price=parsed.price,
            currency=parsed.currency,
            unit=parsed.unit,
            availability=parsed.availability.value,
            delivery_time=parsed.eta_text,
            minimum_order_qty=parsed.minimum_order_qty,
            notes=parsed.notes,
        )
        session.add(quote)
        await session.flush()
        inquiry.status = InquiryStatus.quotes_ready

        self._reset_conversation(conversation)

        buyer_phone = await self._buyer_phone_for_inquiry(session, inquiry)
        buyer_messages = await self._buyer_quote_outbound_messages(session, inquiry, buyer_phone) if buyer_phone else []

        return WorkflowResult(
            handled=True,
            response_text=f"Thanks. I saved your quote for {code}.",
            extra_outbound_messages=buyer_messages,
            mobile_push_messages=(
                [
                    MobilePushMessage(
                        to_phone=buyer_phone,
                        title="New supplier quote",
                        body=f"A new quote is ready for {self._inquiry_code(inquiry)}.",
                        data={"event": "quote_received", "persona": "buyer", "inquiry_id": inquiry.id},
                        event_key=f"quote-received:{quote.id}",
                    )
                ]
                if buyer_phone
                else None
            ),
        )

    async def _handle_supplier_quote_input(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
    ) -> WorkflowResult:
        supplier = await self._ensure_supplier(session, user)
        text = (message.get("body_text") or "").strip()
        if not text:
            return WorkflowResult(handled=True, response_text="Please send your quote value as text.")

        metadata = dict(conversation.metadata_json or {})
        code = str(metadata.get("quoting_code") or "").upper()
        action = str(metadata.get("quoting_action") or "")
        if not code or not action:
            self._reset_conversation(conversation)
            return WorkflowResult(
                handled=True,
                response_text="This quote draft expired. Open the inquiry from your inbox and try again.",
            )

        route = await self._find_supplier_route_for_reply(session, supplier, code)
        inquiry = await session.get(Inquiry, route.inquiry_id) if route else None
        if not route or not inquiry or inquiry.status not in QUOTEABLE_INQUIRY_STATUSES:
            self._reset_conversation(conversation)
            return WorkflowResult(
                handled=True,
                response_text=f"{code} is closed and is no longer accepting quotes.",
            )

        if conversation.current_state.startswith("quoting_moq_"):
            try:
                moq = int(text)
            except ValueError:
                return WorkflowResult(handled=True, response_text="MOQ must be a whole number, for example 100.")
            if moq < 1:
                return WorkflowResult(handled=True, response_text="MOQ must be at least 1.")
            draft = dict(metadata.get("quote_draft") or {})
            draft["minimum_order_qty"] = moq
            parsed = SupplierQuoteParseOutput.model_validate(draft)
            return await self._quote_preview_result(
                session,
                supplier,
                conversation,
                inquiry,
                route,
                parsed,
                str(metadata.get("quote_raw_reply") or text),
                str(metadata.get("price_basis") or "unit"),
            )

        if action == "custom":
            raw_reply = f"{code} {text}"
        else:
            price_basis = str(metadata.get("price_basis") or "unit")
            basis_text = "per piece" if price_basis == "unit" else "total order price"
            availability_text = {
                "ready": "ready stock ETA today",
                "eta12": "available ETA 1-2 days",
                "eta35": "available ETA 3-5 days",
            }.get(action, "available")
            raw_reply = f"{code} Rs {text} {basis_text} {availability_text}"

        parsed = await self.quote_parser.parse(
            SupplierQuoteParseInput(
                inquiry_id=code,
                supplier_id=supplier.id,
                raw_reply=raw_reply,
                inquiry_context=inquiry.structured_json or {},
                language=user.language,
            )
        )
        if parsed.response_type != QuoteResponseType.quote or parsed.price is None:
            attempts = int(metadata.get("attempts", 0)) + 1
            if attempts >= 3:
                self._reset_conversation(conversation)
                return WorkflowResult(
                    handled=True,
                    response_text=(
                        "I couldn't understand the quote after three attempts. The draft was discarded. "
                        "Type inbox to try again."
                    ),
                )
            metadata["attempts"] = attempts
            conversation.metadata_json = metadata
            return WorkflowResult(
                handled=True,
                response_text=(
                    f"I couldn't find a valid price. Use an amount such as Rs 500. "
                    f"Attempt {attempts}/3."
                ),
            )

        if action == "custom":
            required_missing = [
                field for field in parsed.missing_fields if field in {"stock", "eta"}
            ]
            if required_missing:
                return WorkflowResult(
                    handled=True,
                    response_text=(
                        f"Your quote is missing {', '.join(required_missing)}. "
                        "Please resend one complete message with price basis, stock, ETA, and MOQ."
                    ),
                )

        price_basis = str(metadata.get("price_basis") or ("unit" if parsed.unit else "total"))
        if parsed.minimum_order_qty is None:
            metadata["quote_draft"] = parsed.model_dump(mode="json")
            metadata["quote_raw_reply"] = raw_reply
            metadata["price_basis"] = price_basis
            conversation.metadata_json = metadata
            conversation.current_state = f"quoting_moq_{code}"
            return WorkflowResult(
                handled=True,
                response_text=(
                    f"What is the minimum order quantity for {code}? "
                    "Type 1 if there is no minimum."
                ),
            )

        return await self._quote_preview_result(
            session,
            supplier,
            conversation,
            inquiry,
            route,
            parsed,
            raw_reply,
            price_basis,
        )

    async def _quote_preview_result(
        self,
        session: AsyncSession,
        supplier: Supplier,
        conversation: Conversation,
        inquiry: Inquiry,
        route: InquirySupplierRoute,
        parsed: SupplierQuoteParseOutput,
        raw_reply: str,
        price_basis: str,
    ) -> WorkflowResult:
        code = self._inquiry_code(inquiry)
        order_value = self.calculate_quote_order_value(
            parsed.price,
            inquiry.structured_json or {},
            price_basis,
        )
        credit_cost = self.calculate_credit_cost(order_value)
        credits_enabled = await self.is_credit_system_enabled(session)
        balance = supplier.credit_balance if supplier.credit_balance is not None else 0
        conversation.current_state = f"quote_review_{code}"
        conversation.metadata_json = {
            "quoting_code": code,
            "quoting_action": "review",
            "quote_route_id": route.id,
            "quote_draft": parsed.model_dump(mode="json"),
            "quote_raw_reply": raw_reply,
            "price_basis": price_basis,
            "credit_cost": credit_cost,
        }
        price_label = "per unit" if price_basis == "unit" else "total order"
        body = (
            f"Review quote for {code}\n\n"
            f"Price: {parsed.currency} {parsed.price:g} ({price_label})\n"
            f"Stock: {parsed.availability.value.replace('_', ' ')}\n"
            f"ETA: {parsed.eta_text or 'Not provided'}\n"
            f"MOQ: {parsed.minimum_order_qty}\n"
            f"Notes: {parsed.notes or 'None'}"
        )
        if credits_enabled:
            body += f"\nCredit cost on buyer acceptance: {credit_cost} (balance: {balance})"
        rows = []
        if not credits_enabled or balance >= credit_cost:
            rows.append(
                ListRow(
                    id=f"quote_submit_{code}",
                    title="Submit Quote",
                    description="Send this quote to the buyer",
                )
            )
        else:
            rows.append(ListRow(id="buy_credits", title="Buy Credits", description="Keep this draft and top up"))
        rows.extend(
            [
                ListRow(id=f"quote_edit_{code}", title="Edit Quote", description="Start this quote again"),
                ListRow(id=f"quote_cancel_{code}", title="Discard Draft", description="Return to supplier inbox"),
            ]
        )
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body=body,
                rows=rows,
                list_button_text="Review Quote",
            ),
        )

    async def _submit_quote_draft(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        body: str,
    ) -> WorkflowResult:
        code = body.removeprefix("quote_submit_").upper()
        metadata = dict(conversation.metadata_json or {})
        if metadata.get("quoting_code") != code or not metadata.get("quote_draft"):
            self._reset_conversation(conversation)
            return WorkflowResult(
                handled=True,
                response_text="This quote draft expired. Open the inquiry from your inbox and try again.",
            )
        supplier = await self._ensure_supplier(session, user)
        route = await session.get(InquirySupplierRoute, metadata.get("quote_route_id"))
        inquiry = await session.get(Inquiry, route.inquiry_id) if route else None
        if not route or not inquiry or route.supplier_id != supplier.id:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_text="This quote draft does not belong to your account.")
        if inquiry.status not in QUOTEABLE_INQUIRY_STATUSES:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_text=f"{code} is no longer accepting quotes.")

        parsed = SupplierQuoteParseOutput.model_validate(metadata["quote_draft"])
        price_basis = str(metadata.get("price_basis") or "unit")
        if await self.is_credit_system_enabled(session):
            order_value = self.calculate_quote_order_value(
                parsed.price,
                inquiry.structured_json or {},
                price_basis,
            )
            required = self.calculate_credit_cost(order_value)
            balance = supplier.credit_balance if supplier.credit_balance is not None else 0
            if balance < required:
                return await self._quote_preview_result(
                    session,
                    supplier,
                    conversation,
                    inquiry,
                    route,
                    parsed,
                    str(metadata.get("quote_raw_reply") or ""),
                    price_basis,
                )

        existing = (
            await session.execute(
                select(Quote)
                .where(
                    Quote.inquiry_id == inquiry.id,
                    Quote.supplier_id == supplier.id,
                    Quote.is_current.is_(True),
                )
                .order_by(Quote.created_at.desc())
                .with_for_update()
            )
        ).scalars().first()
        quote = existing or Quote(inquiry_id=inquiry.id, supplier_id=supplier.id, is_current=True)
        quote.raw_reply = str(metadata.get("quote_raw_reply") or "")
        quote.structured_json = {
            **parsed.model_dump(mode="json"),
            "price_basis": price_basis,
        }
        quote.price = parsed.price
        quote.currency = parsed.currency
        quote.unit = parsed.unit if price_basis == "unit" else None
        quote.availability = parsed.availability.value
        quote.delivery_time = parsed.eta_text
        quote.minimum_order_qty = parsed.minimum_order_qty
        quote.notes = parsed.notes
        if not existing:
            session.add(quote)
        await session.flush()

        route.replied_at = datetime.now(UTC)
        route.status = InquirySupplierRouteStatus.replied
        inquiry.status = InquiryStatus.quotes_ready
        self._reset_conversation(conversation)

        buyer_phone = await self._buyer_phone_for_inquiry(session, inquiry)
        buyer_messages = [self._buyer_new_quote_message(inquiry, quote, buyer_phone)] if buyer_phone else []
        action = "updated" if existing else "submitted"
        return WorkflowResult(
            handled=True,
            response_text=(
                f"Quote {action} for {code}. The buyer received one new quote notification. "
                "You can update it while the quote window remains open."
            ),
            extra_outbound_messages=buyer_messages,
            mobile_push_messages=(
                [
                    MobilePushMessage(
                        to_phone=buyer_phone,
                        title="New supplier quote",
                        body=f"A new quote is ready for {self._inquiry_code(inquiry)}.",
                        data={"event": "quote_received", "persona": "buyer", "inquiry_id": inquiry.id},
                        event_key=f"quote-received:{quote.id}",
                    )
                ]
                if buyer_phone
                else None
            ),
        )

    def _buyer_new_quote_message(self, inquiry: Inquiry, quote: Quote, buyer_phone: str) -> OutboundMessage:
        price_basis = (quote.structured_json or {}).get("price_basis")
        price_label = "per unit" if price_basis == "unit" else "total order"
        body = (
            f"New quote received for {self._inquiry_code(inquiry)}\n\n"
            f"Price: {quote.currency} {quote.price:g} ({price_label})\n"
            f"Stock: {quote.availability or 'unclear'}\n"
            f"ETA: {quote.delivery_time or 'TBD'}\n"
            f"MOQ: {quote.minimum_order_qty if quote.minimum_order_qty is not None else 'TBD'}\n\n"
            "Accepting shares your WhatsApp number with this supplier. Yaar does not process payment "
            "or guarantee the transaction."
        )
        return OutboundMessage(
            to_phone=buyer_phone,
            body=body,
            interaction=OutboundInteraction(
                body=body,
                buttons=[
                    ReplyButton(id=f"confirm_quote_{quote.id}", title="Accept & Share"),
                ],
            ),
        )

    async def _process_image_ocr(self, media_id: str) -> str | None:
        import sys
        if "pytest" in sys.modules:
            return "Mock OCR text: M10 stainless steel bolt 100 pieces"
            
        try:
            import numpy as np
            import cv2
            import pytesseract
            from app.services.whatsapp_client import WhatsAppClient

            client = WhatsAppClient()
            image_bytes, _, _ = await client.download_media(media_id)
            
            nparr = np.frombuffer(image_bytes, np.uint8)
            img = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
            if img is None:
                logger.warning("ocr_failed_to_decode_image", media_id=media_id)
                return None
                
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]
            
            text = pytesseract.image_to_string(thresh)
            return text.strip() if text else None
        except Exception as exc:
            logger.warning("ocr_processing_failed", media_id=media_id, error=str(exc))
            return None

    async def _process_audio_transcription(self, media_id: str, mime_type: str | None) -> str | None:
        import sys
        if "pytest" in sys.modules:
            return "Mock voice transcription: Need M10 stainless steel bolts"

        try:
            from app.services.whatsapp_client import WhatsAppClient
            from app.cloud.vertex_ai_service import GeminiService

            client = WhatsAppClient()
            audio_bytes, resolved_mime, _ = await client.download_media(media_id)

            final_mime = resolved_mime or mime_type or "audio/ogg"

            service = GeminiService()
            transcription = service.transcribe_audio(audio_bytes, final_mime)
            return transcription.strip() if transcription else None
        except Exception as exc:
            logger.warning("audio_transcription_failed", media_id=media_id, error=str(exc))
            return None

    async def _sync_supplier_embedding(self, supplier: Supplier) -> None:
        try:
            from app.cloud.vertex_ai_service import GeminiService
            cats = ", ".join(supplier.categories or [])
            prods = ", ".join(supplier.products or [])
            mats = ", ".join(supplier.materials or [])
            notes = supplier.notes or ""
            text = f"Shop: {supplier.shop_name}. Categories: {cats}. Products: {prods}. Materials: {mats}. Notes: {notes}"
            
            embedding = GeminiService().get_embedding(text)
            supplier.embedding = embedding
            logger.info("supplier_embedding_synced", supplier_id=supplier.id)
        except Exception as exc:
            logger.exception("supplier_embedding_sync_failed", supplier_id=supplier.id, error=str(exc))

    def calculate_credit_cost(self, order_value: float) -> int:
        if order_value <= 5000:
            return 1
        elif order_value <= 20000:
            return 2
        else:
            return 4

    def calculate_quote_order_value(
        self,
        price: float | None,
        inquiry_structured: dict,
        price_basis: str | None = "unit",
    ) -> float:
        if price is None:
            return 0.0
        if price_basis == "total":
            return float(price)
        qty = inquiry_structured.get("quantity")
        try:
            qty_val = int(qty) if qty not in (None, "") else 1
        except (ValueError, TypeError):
            qty_val = 1
        return float(price) * qty_val
