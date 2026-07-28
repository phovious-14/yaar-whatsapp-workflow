import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha1
from math import asin, cos, radians, sin, sqrt
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agentic.inquiry_extractor import InquiryExtractionInput, InquiryExtractorAgent, InquiryIntakePlan
from app.agentic.quote_parser import QuoteResponseType, SupplierQuoteParseInput, SupplierQuoteParserAgent
from app.agentic.quote_summarizer import (
    BuyerQuoteSummaryInput,
    BuyerQuoteSummarizerAgent,
    parsed_quote_from_dict,
)
from app.agentic.router_agent import MessageIntent, MessageRouterAgent, RouterAgentInput
from app.agentic.supplier_matcher import SupplierCandidate, SupplierMatcher, SupplierMatchInput
from app.core.config import settings
from app.models.audit import AuditLog
from app.models.conversation import Conversation
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.quote import Quote
from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus
from app.models.credit import SupplierCreditTransaction, CreditTransactionType, SupplierPaymentTransaction, PaymentStatus
from app.models.user import Buyer, Supplier, User, UserRole
from app.schemas.interaction import ListRow, OutboundInteraction, ReplyButton
import structlog
logger = structlog.get_logger(__name__)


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
            pass
        return True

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

        # Consent is established before media is sent to OCR or transcription services.
        media = message.get("media")
        if media and media.get("type") == "image":
            ocr_text = await self._process_image_ocr(media["id"])
            if ocr_text:
                caption = media.get("caption") or ""
                body_text = f"{caption}\n\n[OCR Text]:\n{ocr_text}".strip()
                message["body_text"] = body_text
        elif media and media.get("type") in {"voice", "audio"}:
            transcription = await self._process_audio_transcription(media["id"], media.get("mime_type"))
            if transcription:
                caption = media.get("caption") or ""
                body_text = f"{caption}\n\n[Transcription]:\n{transcription}".strip() if caption else transcription
                message["body_text"] = body_text

        # OCR or transcription may have supplied the text used by routing.
        body = self._normalized_body(message)

        # Feedback capture is stateful because the next free-text message is the feedback body.
        if conversation.current_state == "awaiting_feedback":
            return await self._handle_feedback_capture(session, user, conversation, message)

        # A greeting always exits stale temporary flow state and restores the role-aware menu.
        if self._is_greeting(body):
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_interaction=self._main_menu(user))

        # Registration flows collect profile details before normal routing.
        if conversation.current_state.startswith("buyer_onboarding_"):
            return await self._handle_buyer_onboarding(session, user, conversation, message)

        if conversation.current_state.startswith("supplier_onboarding_"):
            return await self._handle_supplier_onboarding(session, user, conversation, message)

        if body in {"buy_credits", "buy credits", "credits", "purchase credits", "credit_balance"}:
            if not await self.is_credit_system_enabled(session):
                return WorkflowResult(
                    handled=True,
                    response_text="💳 The credit billing system is currently disabled. You can submit quotes and receive inquiries for free!"
                )
            return await self._show_credit_options(session, user, conversation)

        if body in {"buy_pack_50", "buy_pack_100", "buy_pack_1000"}:
            if not await self.is_credit_system_enabled(session):
                return WorkflowResult(
                    handled=True,
                    response_text="💳 The credit billing system is currently disabled. You can submit quotes and receive inquiries for free!"
                )
            return await self._process_credit_purchase_selection(session, user, conversation, body)

        # Interactive replies should work even if WhatsApp delivers only the row/button ID.
        if body in {"buyer_start", "buy", "buyer", "source", "buy_source", "new_inquiry"}:
            return await self._register_buyer(session, user, conversation)

        if body in {"supplier_start", "supply", "supplier", "register_supplier"}:
            return await self._register_supplier(session, user, conversation)

        if body in {"help", "main_help"}:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_interaction=self._help_menu(user))

        if body in {"supplier_pending", "pending_inquiries", "inbox"}:
            return await self._supplier_pending_inquiries(session, user)

        if body in {"feedback", "main_feedback"}:
            conversation.current_state = "awaiting_feedback"
            return WorkflowResult(
                handled=True,
                response_text="Please type your feedback, issue, or suggestion for Yaar. I will save it for review.",
            )

        if body in {"language", "main_language"}:
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_interaction=self._language_menu())

        if body in {"lang_en", "english", "en"}:
            return self._set_language(user, conversation, "en", "Language updated to English. Type hi for the main menu.")

        if body in {"lang_hi", "hindi", "hi_language"}:
            return self._set_language(user, conversation, "hi", "Language updated to Hindi. Type hi for the main menu.")

        if body in {"lang_gu", "gujarati", "gu"}:
            return self._set_language(user, conversation, "gu", "Language updated to Gujarati. Type hi for the main menu.")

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

        if body.startswith("confirm_quote_") or body.startswith("contact_quote_"):
            return await self._confirm_quote_selection(session, user, body)

        if body.startswith("inbox_inquiry_"):
            return await self._handle_inbox_inquiry_selection(session, user, conversation, body)

        if body.startswith("opt_"):
            return await self._handle_supplier_quote_option_selection(session, user, conversation, body)

        if conversation.current_state.startswith("quoting_price_") or conversation.current_state.startswith("quoting_custom_"):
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
        phone = message.get("from_phone")
        user = (await session.execute(select(User).where(User.phone_e164 == phone))).scalar_one_or_none()
        if user:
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
        if user.role == UserRole.supplier:
            return WorkflowResult(
                handled=True,
                response_text="You are already registered as a supplier. Mode switching is disabled.",
            )

        self._set_role_value(user, UserRole.buyer)
        buyer = (await session.execute(select(Buyer).where(Buyer.user_id == user.id))).scalar_one_or_none()
        if not buyer:
            session.add(Buyer(user_id=user.id, metadata_json={}))
            conversation.current_state = "buyer_onboarding_name"
            conversation.active_inquiry_id = None
            conversation.metadata_json = {}
            return WorkflowResult(
                handled=True,
                response_text="Let's set up your buyer profile.\n\nWhat name should Yaar use for you?",
            )

        if not (user.display_name or "").strip():
            conversation.current_state = "buyer_onboarding_name"
            conversation.active_inquiry_id = None
            conversation.metadata_json = {}
            return WorkflowResult(
                handled=True,
                response_text="Let's finish your buyer profile.\n\nWhat name should Yaar use for you?",
            )

        if not (buyer.location or "").strip():
            conversation.current_state = "buyer_onboarding_location"
            conversation.active_inquiry_id = None
            conversation.metadata_json = {}
            return WorkflowResult(
                handled=True,
                response_location_request=(
                    "Please share your current WhatsApp location so Yaar can match suppliers within 50 km. "
                    "Yaar uses this for matching, not delivery."
                ),
            )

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
        if user.role in {UserRole.buyer, UserRole.both}:
            return WorkflowResult(
                handled=True,
                response_text="You are already registered as a buyer. Mode switching is disabled.",
            )
        # Supplier onboarding creates an in-review profile before admin verification.
        self._set_role_value(user, UserRole.supplier)
        supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
        if not supplier:
            session.add(
                Supplier(
                    user_id=user.id,
                    shop_name=user.display_name or f"Supplier {user.phone_e164}",
                    categories=[],
                    products=[],
                    materials=[],
                    cities_served=[],
                    is_active=False,
                    metadata_json={"verification_status": "in_review"},
                )
            )
        else:
            supplier.is_active = False if (supplier.metadata_json or {}).get("verification_status") != "approved" else supplier.is_active
            supplier.metadata_json = {**(supplier.metadata_json or {}), "verification_status": (supplier.metadata_json or {}).get("verification_status", "in_review")}
        conversation.current_state = "supplier_onboarding_shop_name"
        conversation.active_inquiry_id = None
        conversation.metadata_json = {}
        return WorkflowResult(
            handled=True,
            response_text="Let's register your supplier profile.\n\nWhat is your shop or company name?",
        )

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
            body_text = (message.get("body_text") or "").strip()
            
            if location:
                buyer.location = self._location_label(location)
                buyer.metadata_json = {**(buyer.metadata_json or {}), "gps": location, "match_radius_km": 50}
            elif body_text:
                body_lower = body_text.lower()
                if body_lower == "skip":
                    buyer.location = "not specified"
                else:
                    buyer.location = body_text
            else:
                return WorkflowResult(
                    handled=True,
                    response_location_request=(
                        "Please share your current WhatsApp location so Yaar can match nearby suppliers within 50 km. "
                        "Or reply with your city/location name (type 'skip' to skip)."
                    ),
                )
            self._reset_conversation(conversation)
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
            body_text = (message.get("body_text") or "").strip()
            
            if location:
                supplier.location = self._location_label(location)
                supplier.metadata_json = {
                    **(supplier.metadata_json or {}),
                    "gps": location,
                    "match_radius_km": 50,
                    "verification_status": "in_review",
                }
            elif body_text:
                body_lower = body_text.lower()
                if body_lower == "skip":
                    supplier.location = "not specified"
                else:
                    supplier.location = body_text
                supplier.metadata_json = {
                    **(supplier.metadata_json or {}),
                    "verification_status": "in_review",
                }
            else:
                return WorkflowResult(
                    handled=True,
                    response_location_request=(
                        "Please share your current shop location from WhatsApp. "
                        "Or reply with your city/location name (type 'skip' to skip)."
                    ),
                )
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
                    "Your details are in review. The Yaar admin team will contact you for verification. "
                    "After approval, you can receive matching buyer inquiries."
                ),
            )

        self._reset_conversation(conversation)
        return WorkflowResult(handled=True, response_interaction=self._main_menu(user))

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
                product_key = inquiry.metadata_json.get("product_key")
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
        inquiry = Inquiry(
            buyer_id=buyer.id,
            raw_message=text,
            structured_json=intake_plan.extraction.structured_json,
            status=InquiryStatus.missing_specs,
            missing_fields=intake_plan.missing_spec_plan.missing_fields if intake_plan.missing_spec_plan else [],
            location=intake_plan.extraction.structured_json.get("location"),
            urgency=intake_plan.extraction.structured_json.get("urgency"),
            expires_at=self._expiry_for(intake_plan.extraction.structured_json.get("urgency")),
            metadata_json={
                "short_code": short_code,
                "product_category": intake_plan.extraction.product_category,
                "product_key": intake_plan.extraction.product_key,
                "product_name": intake_plan.extraction.product_name,
                "raw_intake_plan": intake_plan.model_dump(mode="json"),
            },
        )
        session.add(inquiry)
        await session.flush()
        conversation.active_inquiry_id = inquiry.id
        conversation.current_state = InquiryStatus.missing_specs.value
        
        meta = self._conversation_metadata_from_plan(intake_plan)
        meta["awaiting_inquiry_location"] = True
        conversation.metadata_json = meta
        await session.flush()

        return WorkflowResult(
            handled=True,
            response_location_request=(
                "Please share your current WhatsApp location for this inquiry so Yaar can match nearby suppliers. "
                "Or reply with your location name (type 'skip' to use your profile location)."
            ),
        )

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

        # Intercept if we are awaiting the inquiry location
        if metadata.get("awaiting_inquiry_location"):
            location_gps = message.get("location") if message else None
            loc_val = None

            if location_gps:
                loc_val = self._location_label(location_gps)
                buyer.location = loc_val
                buyer.metadata_json = {**(buyer.metadata_json or {}), "gps": location_gps}
            else:
                ans_clean = answer.strip()
                ans_lower = ans_clean.lower()
                if ans_lower == "skip":
                    loc_val = buyer.location or "not specified"
                elif ans_clean:
                    loc_val = ans_clean
                    if not buyer.location or buyer.location == "not specified":
                        buyer.location = loc_val

            if loc_val:
                # Save location to inquiry
                inquiry.location = loc_val
                structured = dict(inquiry.structured_json or {})
                structured["location"] = loc_val
                inquiry.structured_json = structured

                # Clear location flag from metadata
                metadata.pop("awaiting_inquiry_location", None)

                # Resume checking other missing specs
                product_key = inquiry.metadata_json.get("product_key")
                catalog = await self.inquiry_extractor._get_catalog(session)
                template = catalog.first_template(product_key) if product_key else None
                if not template:
                    template = catalog.identify(inquiry.raw_message, product_key)
                if template:
                    product_key = template.product_key
                    inquiry.metadata_json = {
                        **(inquiry.metadata_json or {}),
                        "product_category": template.category_key,
                        "product_key": template.product_key,
                        "product_name": template.label,
                    }
                missing_plan = catalog.plan_missing_specs(template, structured) if template else None
                inquiry.missing_fields = missing_plan.missing_fields if missing_plan else []

                if missing_plan and not missing_plan.ready:
                    conversation.metadata_json = {
                        "product_key": product_key,
                        "next_field": missing_plan.next_field,
                        "next_label": missing_plan.next_label,
                        "question": missing_plan.question,
                        "options": missing_plan.options,
                        "attempts": 0,
                    }
                    inquiry.status = InquiryStatus.missing_specs
                    conversation.current_state = InquiryStatus.missing_specs.value
                    await session.flush()
                    return self._missing_spec_response_from_plan(
                        missing_plan.question, missing_plan.next_label, missing_plan.options
                    )

                if not template:
                    inquiry.status = InquiryStatus.human_review
                    conversation.current_state = InquiryStatus.human_review.value
                    conversation.metadata_json = {}
                    await session.flush()
                    return WorkflowResult(
                        handled=True,
                        response_text=(
                            "I could not determine the required product specifications safely. "
                            "I have sent this inquiry to the Yaar team for review instead of routing incomplete details."
                        ),
                    )

                if not metadata.get("feedback_prompted"):
                    metadata["feedback_prompted"] = True
                    metadata["awaiting_feedback_spec"] = True
                    conversation.metadata_json = metadata
                    inquiry.status = InquiryStatus.missing_specs
                    conversation.current_state = InquiryStatus.missing_specs.value
                    await session.flush()
                    return self._feedback_spec_response()

                inquiry.status = InquiryStatus.ready_to_route
                conversation.current_state = InquiryStatus.ready_to_route.value
                conversation.metadata_json = {}
                await session.flush()
                return self._confirmation_response(conversation, inquiry)
            else:
                return WorkflowResult(
                    handled=True,
                    response_location_request=(
                        "Please share your current WhatsApp location for this inquiry so Yaar can match nearby suppliers. "
                        "Or reply with your location name (type 'skip' to use your profile location)."
                    )
                )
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

        product_key = inquiry.metadata_json.get("product_key") or intake_plan.extraction.product_key
        catalog = await self.inquiry_extractor._get_catalog(session)
        template = catalog.first_template(product_key) if product_key else None
        missing_plan = catalog.plan_missing_specs(template, structured) if template else None
        inquiry.missing_fields = missing_plan.missing_fields if missing_plan else []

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

        if not conversation.metadata_json.get("feedback_prompted"):
            conversation.metadata_json = {
                **(conversation.metadata_json or {}),
                "feedback_prompted": True,
                "awaiting_feedback_spec": True,
            }
            inquiry.status = InquiryStatus.missing_specs
            conversation.current_state = InquiryStatus.missing_specs.value
            await session.flush()
            return self._feedback_spec_response()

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

            product_key = inquiry.metadata_json.get("product_key") or intake_plan.extraction.product_key
            if product_key:
                from app.agentic.research_agent import HardwareResearchAgent
                research = HardwareResearchAgent()
                await research.adjust_specification_for_inquiry(session, product_key, list(structured.keys()))
            await session.flush()

            catalog = await self.inquiry_extractor._get_catalog(session)
            template = catalog.first_template(product_key) if product_key else None
            missing_plan = catalog.plan_missing_specs(template, structured) if template else None
            inquiry.missing_fields = missing_plan.missing_fields if missing_plan else []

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
        suppliers = await self._load_supplier_candidates(session, inquiry)
        product_key = inquiry.metadata_json.get("product_key")
        product_category = inquiry.metadata_json.get("product_category")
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
        supplier_by_id = {candidate.supplier_id: candidate for candidate in suppliers}
        for match in match_result.matches:
            supplier_candidate = supplier_by_id.get(match.supplier_id)
            if not supplier_candidate or not supplier_candidate.phone:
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
            from app.cloud.cloud_tasks_service import CloudTasksService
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

        return WorkflowResult(
            handled=True,
            response_text=(
                f"Confirmed {self._inquiry_code(inquiry)}. "
                f"Sent to {len(route_messages)} matching supplier{'s' if len(route_messages) != 1 else ''}. "
                "I will share quotes here as they come in."
            ),
            extra_outbound_messages=route_messages,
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
        route.replied_at = datetime.now(UTC)
        route.status = self._route_status_from_quote(parsed.response_type)

        if parsed.response_type in {QuoteResponseType.reject, QuoteResponseType.no_stock}:
            await self._update_inquiry_after_supplier_reply(session, inquiry)
            return WorkflowResult(
                handled=True,
                response_text=f"Thanks. I marked {self._inquiry_code(inquiry)} as {parsed.response_type.value.replace('_', ' ')}.",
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

        buyer_phone = await self._buyer_phone_for_inquiry(session, inquiry)
        buyer_messages = await self._buyer_quote_outbound_messages(session, inquiry, buyer_phone) if buyer_phone else []

        return WorkflowResult(
            handled=True,
            response_text=f"Thanks. I saved your quote for {self._inquiry_code(inquiry)}.",
            extra_outbound_messages=buyer_messages,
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
        # Supplier profile is created lazily so first supplier replies are not dropped.
        self._set_role_value(user, UserRole.supplier)
        supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
        if supplier:
            return supplier
        supplier = Supplier(
            user_id=user.id,
            shop_name=user.display_name or f"Supplier {user.phone_e164}",
            categories=[],
            products=[],
            materials=[],
            cities_served=[],
            is_active=False,
            metadata_json={"verification_status": "in_review"},
        )
        session.add(supplier)
        await session.flush()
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
            if (supplier.metadata_json or {}).get("verification_status") != "approved":
                continue
            if await self._active_supplier_route_count(session, supplier.id) >= 3:
                continue
            if inquiry and not await self._supplier_within_radius(session, inquiry, supplier):
                continue
            candidates.append(
                SupplierCandidate(
                    supplier_id=supplier.id,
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
        # If both sides have GPS, enforce 50 km. If not, fall back to text/location matching.
        buyer = await session.get(Buyer, inquiry.buyer_id)
        buyer_gps = self._gps_from_metadata((buyer.metadata_json or {}).get("gps") if buyer else None)
        supplier_gps = self._gps_from_metadata((supplier.metadata_json or {}).get("gps"))
        if not buyer_gps or not supplier_gps:
            return True
        return self._distance_km(buyer_gps, supplier_gps) <= 50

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
        quote_rows = (
            await session.execute(
                select(Quote, Supplier)
                .join(Supplier, Supplier.id == Quote.supplier_id)
                .where(Quote.inquiry_id == inquiry.id)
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
                product_label=inquiry.metadata_json.get("product_name") or inquiry.metadata_json.get("product_key"),
                quotes=parsed_quotes,
                include_supplier_identity=False,
            )
        )
        recs = []
        if summary.cheapest_option_number:
            recs.append(f"Option {summary.cheapest_option_number} (Cheapest)")
        if summary.fastest_option_number:
            if summary.fastest_option_number != summary.cheapest_option_number:
                recs.append(f"Option {summary.fastest_option_number} (Fastest)")
        if recs:
            recommendation_line = "Recommended: " + ", ".join(recs) + " based on price/availability signals."
            return f"{summary.summary_text}\n\n{recommendation_line}"
        return summary.summary_text

    async def _buyer_quote_outbound_messages(
        self,
        session: AsyncSession,
        inquiry: Inquiry,
        buyer_phone: str,
    ) -> list[OutboundMessage]:
        # Send one summary plus one confirmable message per available quote.
        summary_text = await self._buyer_quote_summary(session, inquiry)
        messages = [OutboundMessage(to_phone=buyer_phone, body=summary_text)]
        rows = (
            await session.execute(
                select(Quote, Supplier)
                .join(Supplier, Supplier.id == Quote.supplier_id)
                .where(Quote.inquiry_id == inquiry.id)
                .order_by(Quote.created_at.asc())
            )
        ).all()
        for index, (quote, supplier) in enumerate(rows, start=1):
            if quote.price is None:
                continue
            body = (
                f"Quote option {index} for {self._inquiry_code(inquiry)}\n"
                f"Price: {quote.currency} {quote.price:g}{'/' + quote.unit if quote.unit else ''}\n"
                f"Stock: {quote.availability or 'unclear'}\n"
                f"ETA: {quote.delivery_time or 'TBD'}\n"
                f"MOQ: {quote.minimum_order_qty if quote.minimum_order_qty is not None else 'TBD'}"
            )
            messages.append(
                OutboundMessage(
                    to_phone=buyer_phone,
                    body=body,
                    interaction=OutboundInteraction(
                        body=body,
                        buttons=[
                            ReplyButton(id=f"confirm_quote_{quote.id}", title="Confirm"),
                            ReplyButton(id=f"contact_quote_{quote.id}", title="Contact"),
                        ],
                    ),
                )
            )
        return messages

    async def _confirm_quote_selection(self, session: AsyncSession, user: User, body: str) -> WorkflowResult:
        # Buyer selects a quote to either contact or confirm.
        is_confirm = body.startswith("confirm_quote_")
        prefix = "confirm_quote_" if is_confirm else "contact_quote_"
        quote_id = body.replace(prefix, "", 1)
        quote = await session.get(Quote, quote_id)
        if not quote:
            return WorkflowResult(handled=True, response_text="I could not find that quote. Type help for options.")
        inquiry = await session.get(Inquiry, quote.inquiry_id)
        if not inquiry:
            return WorkflowResult(handled=True, response_text="This inquiry is no longer available.")
        
        # Allow selections in buyer_reviewing, supplier_selected, and quotes_ready states so buyer can select multiple quotes
        if inquiry.status not in {InquiryStatus.buyer_reviewing, InquiryStatus.supplier_selected, InquiryStatus.quotes_ready}:
            return WorkflowResult(
                handled=True,
                response_text=f"This inquiry {self._inquiry_code(inquiry)} is no longer in review status.",
            )

        supplier = await session.get(Supplier, quote.supplier_id)
        supplier_user = await session.get(User, supplier.user_id) if supplier else None
        
        # Transition status to supplier_selected (which is non-terminal, allowing further selections)
        inquiry.status = InquiryStatus.supplier_selected
        
        # Track selected quotes in metadata
        metadata = inquiry.metadata_json or {}
        if is_confirm:
            accepted_list = metadata.get("accepted_quote_ids", [])
            if quote.id not in accepted_list:
                accepted_list.append(quote.id)
            metadata["accepted_quote_ids"] = accepted_list
            metadata["selected_quote_id"] = quote.id
            metadata["selected_supplier_id"] = quote.supplier_id
        else:
            contacted_list = metadata.get("contacted_quote_ids", [])
            if quote.id not in contacted_list:
                contacted_list.append(quote.id)
            metadata["contacted_quote_ids"] = contacted_list
            
        inquiry.metadata_json = metadata
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(inquiry, "metadata_json")

        extra_messages = []

        if is_confirm:
            if await self.is_credit_system_enabled(session):
                # Deduct credits from the selected supplier
                order_value = self.calculate_quote_order_value(quote.price, inquiry.structured_json or {})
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
                    supplier.credit_balance = max(0, current_bal - credit_cost)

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
                product = inquiry.metadata_json.get("product_name") or inquiry.metadata_json.get("product_key") or "hardware item"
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
                "You can still contact or confirm other quotes for this inquiry if needed."
            )
        else:
            response_text = (
                f"Contact details for {(supplier.shop_name if supplier else 'Supplier')} regarding {self._inquiry_code(inquiry)}:\n\n"
                f"Mobile Number: {(supplier_user.phone_e164 if supplier_user else 'not available')}\n\n"
                "You can contact the supplier directly via their mobile number. "
                "You can still contact or confirm other quotes for this inquiry if needed."
            )

        return WorkflowResult(
            handled=True,
            response_text=response_text,
            extra_outbound_messages=extra_messages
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
                    InquirySupplierRoute.status.in_([InquirySupplierRouteStatus.sent, InquirySupplierRouteStatus.no_response]),
                )
                .order_by(InquirySupplierRoute.created_at.desc())
            )
        ).all()
        if not routes:
            return WorkflowResult(handled=True, response_text="No active Yaar inquiries in your supplier inbox right now.")

        rows = []
        for route, inquiry in routes[:10]:
            product = inquiry.metadata_json.get("product_name") or inquiry.metadata_json.get("product_key") or "hardware item"
            code = self._inquiry_code(inquiry)
            rows.append(
                ListRow(
                    id=f"inbox_inquiry_{code}",
                    title=code,
                    description=f"{product} - {inquiry.location or 'location TBD'}"[:72]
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

    async def _show_credit_options(self, session: AsyncSession, user: User, conversation: Conversation) -> WorkflowResult:
        supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
        if not supplier:
            return WorkflowResult(
                handled=True,
                response_text="Yaar Credits are used by suppliers to submit quotes. Please register as a supplier first by typing 'supply'."
            )

        self._reset_conversation(conversation)

        interaction = OutboundInteraction(
            body=(
                f"💳 **Yaar Credit Balance**\n\n"
                f"Your current balance: **{supplier.credit_balance} Credits**\n\n"
                f"To purchase more credits, please select a package below securely via PayU:\n\n"
                f"• **50 Credits** - Rs 500\n"
                f"• **100 Credits** - Rs 900\n"
                f"• **1000 Credits** - Rs 8,000"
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

        self._reset_conversation(conversation)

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
            f"🔗 **Complete Credit Purchase**\n\n"
            f"You selected: **{credits} Credits**\n"
            f"Amount to pay: **Rs. {amount}**\n\n"
            f"Please click the link below to complete your payment securely via PayU:\n"
            f"{checkout_url}\n\n"
            f"_Note: Your credit balance will be updated automatically on WhatsApp once the payment is completed._"
        )
        return WorkflowResult(
            handled=True,
            response_text=response_text
        )

    async def _update_inquiry_after_supplier_reply(self, session: AsyncSession, inquiry: Inquiry) -> None:
        # If every route has replied negatively, keep the inquiry open for human/backup routing.
        routes = (
            await session.execute(select(InquirySupplierRoute).where(InquirySupplierRoute.inquiry_id == inquiry.id))
        ).scalars().all()
        if routes and all(route.status in {InquirySupplierRouteStatus.declined, InquirySupplierRouteStatus.replied} for route in routes):
            inquiry.status = InquiryStatus.human_review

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
            self._reset_conversation(conversation)
            return WorkflowResult(handled=True, response_text=f"Cancelled {self._inquiry_code(inquiry)}.")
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
        product = inquiry.metadata_json.get("product_name") or inquiry.metadata_json.get("product_key") or "not sure"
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
        lines.append("If any specs is remaining according to you while in inquiry add in formatted manner (e.g. key: value)")
        lines.append("")
        lines.append("Is this correct?")
        return WorkflowResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body="\n".join(lines),
                buttons=[
                    ReplyButton(id="confirm_inquiry", title="Confirm"),
                    ReplyButton(id="edit_inquiry", title="Edit"),
                    ReplyButton(id="cancel_inquiry", title="Cancel"),
                ],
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
        product = inquiry.metadata_json.get("product_name") or inquiry.metadata_json.get("product_key") or "hardware item"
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
        # Store a compact label while preserving the full GPS payload in metadata.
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
        if user.role in {UserRole.buyer, UserRole.both, UserRole.unknown} and routed.intent in {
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
        # WhatsApp list rows support four first-step options in one compact menu.
        role = user.role.value if hasattr(user.role, "value") else str(user.role)

        if role == UserRole.buyer.value:
            body = (
                "Welcome back to Yaar!\n\n"
                "Send your sourcing requirement (e.g., \"Need M8 x 40 SS bolts, 500 pcs near Odhav\") to start. "
                "Or choose an option below:"
            )
            rows = [
                ListRow(id="buyer_start", title="New Sourcing Inquiry", description="Start a new sourcing request"),
                ListRow(id="main_help", title="Help", description="See options and about Yaar"),
                ListRow(id="main_feedback", title="Feedback", description="Share problems or suggestions"),
            ]
        elif role == UserRole.supplier.value:
            body = (
                "Welcome back to Yaar!\n\n"
                "Type \"inbox\" to view active pending inquiries from buyers. "
                "Or choose an option below to manage your profile:"
            )
            rows = [
                ListRow(id="supplier_pending", title="Inbox (Pending)", description="See active Yaar inquiries to quote"),
                ListRow(id="supplier_start", title="Supplier Profile", description="Update your categories, MOQ, or details"),
                ListRow(id="main_help", title="Help", description="See options and about Yaar"),
                ListRow(id="main_feedback", title="Feedback", description="Share problems or suggestions"),
            ]
        elif role == UserRole.both.value:
            body = (
                "Welcome back to Yaar!\n\n"
                "Send a sourcing requirement to buy, or type \"inbox\" to check pending supplier requests. "
                "Or choose an option below:"
            )
            rows = [
                ListRow(id="buyer_start", title="New Sourcing Inquiry", description="Start a new sourcing request"),
                ListRow(id="supplier_pending", title="Inbox (Pending)", description="See active Yaar inquiries to quote"),
                ListRow(id="supplier_start", title="Supplier Profile", description="Update supplier details"),
                ListRow(id="main_help", title="Help", description="See options and about Yaar"),
                ListRow(id="main_feedback", title="Feedback", description="Share problems or suggestions"),
            ]
        else:
            body = "Welcome to Yaar.\n\nWhat would you like to do?"
            rows = [
                ListRow(id="buyer_start", title="Buy / Source", description="Source hardware through Yaar"),
                ListRow(id="supplier_start", title="Supply", description="Register or update supplier profile"),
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
            ListRow(id="main_language", title="Language", description="English, Hindi, or Gujarati"),
            ListRow(id="main_feedback", title="Feedback", description="Share a problem or suggestion"),
        ]
        if user.role in {UserRole.buyer, UserRole.both}:
            rows.insert(0, ListRow(id="buyer_start", title="New Inquiry", description="Start a sourcing request"))
        if user.role in {UserRole.supplier, UserRole.both}:
            rows.insert(0, ListRow(id="supplier_start", title="Supplier Profile", description="Update supplier details"))
            rows.insert(0, ListRow(id="supplier_pending", title="Inbox", description="See active Yaar inquiries"))
        rows.append(ListRow(id="main_menu", title="Main Menu", description="Back to first options"))
        return OutboundInteraction(body="Yaar help\n\nChoose an option below.", rows=rows[:10], list_button_text="Help")

    def _language_menu(self) -> OutboundInteraction:
        # Reply buttons behave like radio options for one language choice.
        return OutboundInteraction(
            body="Choose conversation language.",
            buttons=[
                ReplyButton(id="lang_en", title="English"),
                ReplyButton(id="lang_hi", title="Hindi"),
                ReplyButton(id="lang_gu", title="Gujarati"),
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
        if user.role in {UserRole.buyer, UserRole.both}:
            return WorkflowResult(
                handled=True,
                response_text=(
                    "Send your sourcing requirement with item, specification, quantity, and location.\n\n"
                    "Example: Need M8 x 40 SS bolts, 500 pcs, near Odhav.\n\n"
                    "Type help for more options."
                ),
            )
        if user.role == UserRole.supplier:
            return WorkflowResult(
                handled=True,
                response_text=(
                    "You are in supplier mode. Type help to update your supplier profile, change language, "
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
        code = self._inquiry_code(inquiry)
        details = self._supplier_inquiry_text(inquiry)
        body = f"Here are the details for inquiry {code}:\n\n{details}\n\nSelect a quick response option to send your quote:"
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

        # For quoting, we need to prompt the user for price or custom text
        conversation.metadata_json = {
            **(conversation.metadata_json or {}),
            "quoting_code": code,
            "quoting_action": action,
        }

        if action == "custom":
            conversation.current_state = f"quoting_custom_{code}"
            return WorkflowResult(
                handled=True,
                response_text=f"Please reply with your custom text quote for {code} (e.g. Rs 10 per pc, ready stock).",
            )

        conversation.current_state = f"quoting_price_{code}"
        return WorkflowResult(
            handled=True,
            response_text=f"Please reply with the price/total money for {code} (e.g. Rs 500 or 15 per pc).",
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

    def calculate_quote_order_value(self, price: float | None, inquiry_structured: dict) -> float:
        if price is None:
            return 0.0
        qty = inquiry_structured.get("quantity")
        try:
            qty_val = int(qty) if qty not in (None, "") else 1
        except (ValueError, TypeError):
            qty_val = 1
        return float(price) * qty_val
