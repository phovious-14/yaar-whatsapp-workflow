from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit import AuditLog
from app.models.conversation import Conversation
from app.models.user import User, UserRole
from app.schemas.interaction import OutboundInteraction, ReplyButton


@dataclass(frozen=True)
class OnboardingResult:
    # The worker uses this shape to know whether onboarding handled the message.
    handled: bool
    response_text: str | None = None
    response_interaction: OutboundInteraction | None = None


class WhatsAppOnboardingService:
    # Minimal WhatsApp shell: menu, help, feedback, and language only.
    async def handle(self, session: AsyncSession, message: dict) -> OnboardingResult:
        user = await self._get_or_create_user(session, message)
        conversation = await self._get_or_create_conversation(session, user)
        body = self._normalized_body(message)

        # Feedback text is captured after the user chooses the feedback option.
        if conversation.current_state == "awaiting_feedback":
            return await self._save_feedback(session, user, conversation, message)

        # A fresh greeting resets temporary state and shows the simple shell menu.
        if body in {"hi", "hello", "hey", "menu", "start", "restart", "reset"}:
            self._reset_conversation(conversation)
            return OnboardingResult(handled=True, response_interaction=self._main_menu())

        # Button/list IDs arrive as body text through the webhook parser.
        if body in {"help", "main_help"}:
            self._reset_conversation(conversation)
            return OnboardingResult(handled=True, response_interaction=self._help_menu())

        if body in {"feedback", "main_feedback"}:
            conversation.current_state = "awaiting_feedback"
            return OnboardingResult(
                handled=True,
                response_text="Please type your feedback, issue, or suggestion for Yaar. I will save it for review.",
            )

        if body in {"language", "main_language"}:
            self._reset_conversation(conversation)
            return OnboardingResult(handled=True, response_interaction=self._language_menu())

        if body in {"lang_en", "english", "en"}:
            return self._set_language(user, conversation, "en", "Language updated to English. Type hi for the main menu.")

        if body in {"lang_hi", "hindi", "hi_language"}:
            return self._set_language(user, conversation, "hi", "Language updated to Hindi. Type hi for the main menu.")

        if body in {"lang_gu", "gujarati", "gu"}:
            return self._set_language(user, conversation, "gu", "Language updated to Gujarati. Type hi for the main menu.")

        if body in {"about", "help_about"}:
            return OnboardingResult(handled=True, response_text=self._about_text(user.language))

        if body in {"back", "main_menu"}:
            self._reset_conversation(conversation)
            return OnboardingResult(handled=True, response_interaction=self._main_menu())

        # The shell intentionally does not process sourcing/routing yet.
        return OnboardingResult(
            handled=True,
            response_text=(
                "Yaar workflow is currently in setup mode. "
                "Type hi for menu, help for options, or feedback to share a note."
            ),
        )

    async def _get_or_create_user(self, session: AsyncSession, message: dict) -> User:
        # The WhatsApp phone number is the stable identity for this local demo.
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
        # One active conversation row stores lightweight state like awaiting feedback.
        conversation = (
            await session.execute(
                select(Conversation)
                .where(Conversation.user_id == user.id)
                .order_by(Conversation.created_at.desc())
            )
        ).scalar_one_or_none()
        if conversation:
            return conversation

        conversation = Conversation(
            user_id=user.id,
            current_state="registered",
            metadata_json={},
        )
        session.add(conversation)
        await session.flush()
        return conversation

    async def _save_feedback(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        message: dict,
    ) -> OnboardingResult:
        # Feedback is stored as an audit log so it can be reviewed later.
        text = (message.get("body_text") or "").strip()
        if not text:
            return OnboardingResult(handled=True, response_text="Please type the feedback text, or type hi to cancel.")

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
        return OnboardingResult(
            handled=True,
            response_text="Thanks. I saved your feedback for the Yaar team. Type hi anytime for the menu.",
        )

    def _set_language(
        self,
        user: User,
        conversation: Conversation,
        language: str,
        response: str,
    ) -> OnboardingResult:
        # Language is remembered for future shell messages.
        user.preferred_language = language
        self._reset_conversation(conversation, keep_language=True)
        return OnboardingResult(handled=True, response_text=response)

    def _reset_conversation(self, conversation: Conversation, keep_language: bool = True) -> None:
        # Only temporary workflow state is cleared; user identity remains.
        conversation.current_state = "registered"
        conversation.active_inquiry_id = None
        conversation.last_intent = None
        conversation.metadata_json = {}

    def _main_menu(self) -> OutboundInteraction:
        # Three buttons keeps the first screen fast and avoids WhatsApp row limits.
        return OutboundInteraction(
            body="Welcome to Yaar.\n\nWhat would you like to do?",
            buttons=[
                ReplyButton(id="main_help", title="Help"),
                ReplyButton(id="main_feedback", title="Feedback"),
                ReplyButton(id="main_language", title="Language"),
            ],
        )

    def _help_menu(self) -> OutboundInteraction:
        # Help stays small while the product workflow is being reset.
        return OutboundInteraction(
            body="Yaar help\n\nChoose an option below.",
            buttons=[
                ReplyButton(id="help_about", title="About Yaar"),
                ReplyButton(id="main_feedback", title="Feedback"),
                ReplyButton(id="main_menu", title="Back"),
            ],
        )

    def _language_menu(self) -> OutboundInteraction:
        # WhatsApp buttons act like radio options for one language choice.
        return OutboundInteraction(
            body="Choose conversation language.",
            buttons=[
                ReplyButton(id="lang_en", title="English"),
                ReplyButton(id="lang_hi", title="Hindi"),
                ReplyButton(id="lang_gu", title="Gujarati"),
            ],
        )

    def _about_text(self, language: str) -> str:
        # Keep this neutral while sourcing automation is intentionally disabled.
        if language == "hi":
            return (
                "Yaar workshops aur businesses ke liye WhatsApp-first sourcing workflow bana raha hai. "
                "Abhi system setup mode mein hai. Type feedback to share problems or ideas."
            )
        if language == "gu":
            return (
                "Yaar workshops ane businesses mate WhatsApp-first sourcing workflow banavi rahyu che. "
                "Haal system setup mode ma che. Tamaru feedback mokalva feedback type karo."
            )
        return (
            "Yaar is building a WhatsApp-first sourcing workflow for workshops and businesses. "
            "The workflow is currently in setup mode. Type feedback to share problems or ideas."
        )

    def _normalized_body(self, message: dict) -> str:
        # Prefer interactive IDs; fall back to typed text.
        text = message.get("interactive_id") or message.get("body_text") or ""
        return str(text).strip().lower()
