from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation
from app.models.product import SupplierCategory
from app.models.user import Buyer, BuyerType, Supplier, User, UserRole
from app.schemas.interaction import OutboundInteraction, ReplyButton


@dataclass(frozen=True)
class OnboardingResult:
    # Tells the worker whether onboarding consumed the message or sourcing should continue.
    handled: bool
    response_text: str | None = None
    response_interaction: OutboundInteraction | None = None
    continue_as_buyer: bool = False


class WhatsAppOnboardingService:
    async def handle(self, session: AsyncSession, message: dict) -> OnboardingResult:
        # Every unknown WhatsApp number starts here before buyer inquiry parsing.
        user = await self._get_or_create_unknown_user(session, message)
        conversation = await self._get_or_create_conversation(session, user)
        text = (message.get("body_text") or "").strip()
        normalized = text.lower()
        location = message.get("location")

        if self._is_menu_request(normalized):
            # Let users restart the menu at any time with common greetings/commands.
            if user.role == UserRole.unknown:
                conversation.state = "idle"
                conversation.memory_json = {}
                await session.commit()
                return self._welcome_menu()
            if user.role == UserRole.buyer:
                await session.commit()
                return OnboardingResult(
                    handled=True,
                    response_text="You are set as a buyer. Send your requirement with item, spec, quantity, and location.",
                )
            if user.role == UserRole.supplier:
                await session.commit()
                return OnboardingResult(
                    handled=True,
                    response_text="You are registered as a supplier. Yaar will send matching inquiries here when available.",
                )

        if user.role == UserRole.supplier and conversation.state == "idle":
            # Existing onboarded suppliers should be treated as quote responders.
            if self._looks_like_supplier_intent(normalized):
                return OnboardingResult(
                    handled=True,
                    response_text="You are already registered as a supplier. Yaar will send matching inquiries here.",
                )
            return OnboardingResult(handled=False)

        if user.role == UserRole.buyer and conversation.state == "idle":
            # Existing buyers can send sourcing inquiries directly.
            if self._looks_like_buyer_intent(normalized) and not self._looks_like_full_inquiry(normalized):
                return OnboardingResult(
                    handled=True,
                    response_text="Send your sourcing requirement like: Need M8 SS bolts 500 pcs near Odhav.",
                )
            return OnboardingResult(handled=False, continue_as_buyer=True)

        if conversation.state == "idle":
            return await self._handle_entry_intent(session, user, conversation, normalized)

        if conversation.state.startswith("supplier_onboarding_"):
            # Continue the step-by-step supplier onboarding tree.
            return await self._handle_supplier_onboarding(session, user, conversation, text, normalized, location)

        if conversation.state == "buyer_ready":
            if self._is_menu_request(normalized) or (
                self._looks_like_buyer_intent(normalized) and not self._looks_like_full_inquiry(normalized)
            ):
                await session.commit()
                return OnboardingResult(
                    handled=True,
                    response_text="Send your sourcing requirement like: Need M8 SS bolts 500 pcs near Odhav.",
                )
            user.role = UserRole.buyer
            conversation.role = UserRole.buyer
            conversation.state = "idle"
            await self._ensure_buyer(session, user)
            await session.commit()
            return OnboardingResult(handled=False, continue_as_buyer=True)

        return OnboardingResult(handled=False)

    async def _handle_entry_intent(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        normalized: str,
    ) -> OnboardingResult:
        # First branch: supplier registration versus buyer sourcing.
        if self._looks_like_supplier_intent(normalized):
            user.role = UserRole.supplier
            conversation.role = UserRole.supplier
            conversation.state = "supplier_onboarding_business_name"
            conversation.memory_json = {}
            await session.commit()
            return OnboardingResult(
                handled=True,
                response_text="Great. I will onboard you as a Yaar supplier. What is your business/shop name?",
            )

        if self._looks_like_buyer_intent(normalized):
            user.role = UserRole.buyer
            conversation.role = UserRole.buyer
            conversation.state = "buyer_ready"
            await self._ensure_buyer(session, user)
            await session.commit()
            if self._looks_like_full_inquiry(normalized):
                # If the first message is already an inquiry, do not force another prompt.
                return OnboardingResult(handled=False, continue_as_buyer=True)
            return OnboardingResult(
                handled=True,
                response_text="Perfect. Send your requirement like item, size/spec, quantity, material, and delivery location.",
            )

        await session.commit()
        return self._welcome_menu()

    async def _handle_supplier_onboarding(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        text: str,
        normalized: str,
        location: dict | None,
    ) -> OnboardingResult:
        # Store partial onboarding answers in conversation memory until the supplier is complete.
        memory = dict(conversation.memory_json or {})

        if conversation.state == "supplier_onboarding_business_name":
            # Step 1: supplier identity.
            memory["business_name"] = text
            conversation.state = "supplier_onboarding_location"
            conversation.memory_json = memory
            await session.commit()
            return OnboardingResult(handled=True, response_text="Which city or area do you supply from?")

        if conversation.state == "supplier_onboarding_location":
            # Step 2: local area/city used for matching nearby inquiries.
            memory["location"] = text
            conversation.state = "supplier_onboarding_gps"
            conversation.memory_json = memory
            await session.commit()
            return OnboardingResult(
                handled=True,
                response_text=(
                    "Please share your shop/warehouse GPS location. "
                    "Yaar uses this only to match nearby inquiries faster, not for delivery."
                ),
            )

        if conversation.state == "supplier_onboarding_gps":
            # Step 3: GPS gives better matching than typed area names.
            if not location:
                return OnboardingResult(
                    handled=True,
                    response_text="Tap the attachment/location option in WhatsApp and share your shop/warehouse location.",
                )
            memory["latitude"] = location.get("latitude")
            memory["longitude"] = location.get("longitude")
            memory["location_address"] = location.get("address") or location.get("name")
            conversation.state = "supplier_onboarding_categories"
            conversation.memory_json = memory
            await session.commit()
            return OnboardingResult(
                handled=True,
                response_text="What categories do you supply? Example: bolts, screws, nuts, washers, MS sheets, fabrication material.",
            )

        if conversation.state == "supplier_onboarding_categories":
            # Step 3: product categories used by the matching engine.
            memory["categories"] = self._split_csv(text)
            conversation.state = "supplier_onboarding_materials"
            conversation.memory_json = memory
            await session.commit()
            return OnboardingResult(
                handled=True,
                response_text="Which materials do you handle? Example: stainless steel, mild steel, brass, aluminium. Reply 'all' if broad.",
            )

        if conversation.state == "supplier_onboarding_materials":
            # Step 4: materials improve quote relevance for hardware requests.
            memory["materials"] = self._split_csv(text)
            conversation.state = "supplier_onboarding_radius"
            conversation.memory_json = memory
            await session.commit()
            return OnboardingResult(handled=True, response_text="What delivery/service radius in km? Reply 0 for pickup only.")

        if conversation.state == "supplier_onboarding_radius":
            # Step 5: delivery radius helps decide whether to route local requests.
            memory["service_radius_km"] = self._parse_int(normalized)
            conversation.memory_json = memory
            await self._complete_supplier_profile(session, user, conversation, memory)
            await session.commit()
            return OnboardingResult(
                handled=True,
                response_text=(
                    "Supplier onboarding complete. Yaar will send matching inquiries here. "
                    "Reply with price, stock, ETA, and MOQ when you receive a request."
                ),
            )

        return OnboardingResult(handled=True, response_text="Please reply with the requested supplier onboarding detail.")

    async def _complete_supplier_profile(
        self,
        session: AsyncSession,
        user: User,
        conversation: Conversation,
        memory: dict,
    ) -> None:
        # Create or update the supplier profile once all WhatsApp onboarding answers exist.
        supplier = (await session.execute(select(Supplier).where(Supplier.user_id == user.id))).scalar_one_or_none()
        if not supplier:
            supplier = Supplier(
                user_id=user.id,
                business_name=memory.get("business_name") or user.display_name or user.phone_e164,
                location=memory.get("location"),
                latitude=memory.get("latitude"),
                longitude=memory.get("longitude"),
                location_address=memory.get("location_address"),
                service_radius_km=memory.get("service_radius_km"),
                metadata_json={"onboarded_from": "whatsapp"},
            )
            session.add(supplier)
            await session.flush()
        else:
            supplier.business_name = memory.get("business_name") or supplier.business_name
            supplier.location = memory.get("location") or supplier.location
            supplier.latitude = memory.get("latitude")
            supplier.longitude = memory.get("longitude")
            supplier.location_address = memory.get("location_address")
            supplier.service_radius_km = memory.get("service_radius_km")

        categories = memory.get("categories") or ["industrial hardware"]
        materials = memory.get("materials") or [None]
        if any(material.lower() == "all" for material in materials if material):
            # `None` material means this supplier can handle broad material requests.
            materials = [None]

        # SupplierCategory rows are the searchable routing index for supplier matching.
        for category in categories:
            for material in materials:
                session.add(
                    SupplierCategory(
                        supplier_id=supplier.id,
                        category=category,
                        material=material,
                        city=supplier.location,
                    )
                )

        conversation.state = "idle"
        conversation.role = UserRole.supplier

    async def _get_or_create_unknown_user(self, session: AsyncSession, message: dict) -> User:
        # Phone number is the stable identity for WhatsApp-first onboarding.
        phone = message["from_phone"]
        user = (await session.execute(select(User).where(User.phone_e164 == phone))).scalar_one_or_none()
        if user:
            return user
        user = User(phone_e164=phone, display_name=message.get("display_name"), role=UserRole.unknown)
        session.add(user)
        await session.flush()
        return user

    async def _get_or_create_conversation(self, session: AsyncSession, user: User) -> Conversation:
        # Conversation stores the current step of the WhatsApp decision tree.
        conversation = (
            await session.execute(select(Conversation).where(Conversation.user_id == user.id).order_by(Conversation.created_at.desc()))
        ).scalar_one_or_none()
        if conversation:
            return conversation
        conversation = Conversation(user_id=user.id, whatsapp_phone=user.phone_e164, role=user.role, state="idle")
        session.add(conversation)
        await session.flush()
        return conversation

    async def _ensure_buyer(self, session: AsyncSession, user: User) -> Buyer:
        # Buyer profile can stay sparse; no signup wall for sourcing.
        buyer = (await session.execute(select(Buyer).where(Buyer.user_id == user.id))).scalar_one_or_none()
        if buyer:
            return buyer
        buyer = Buyer(user_id=user.id, buyer_type=BuyerType.unknown, contact_person_name=user.display_name)
        session.add(buyer)
        await session.flush()
        return buyer

    def _looks_like_supplier_intent(self, normalized: str) -> bool:
        # Simple deterministic intent gate before involving Gemini.
        return normalized in {"2", "supply", "supplier", "sell", "vendor", "supplier_start"} or any(
            token in normalized for token in ["supplier", "vendor", "i supply", "i sell", "register supplier"]
        )

    def _looks_like_buyer_intent(self, normalized: str) -> bool:
        # Buyer phrasing often starts with "need", "require", or local-language variants.
        return normalized in {"1", "buy", "buyer", "source", "buyer_start"} or any(
            token in normalized for token in ["need", "require", "looking for", "buy", "source", "chahiye"]
        )

    def _looks_like_full_inquiry(self, normalized: str) -> bool:
        # A first message with need + quantity is likely already a usable sourcing request.
        has_need = any(token in normalized for token in ["need", "require", "looking for", "chahiye"])
        has_quantity = any(char.isdigit() for char in normalized)
        return has_need and has_quantity

    def _split_csv(self, text: str) -> list[str]:
        # Suppliers often separate categories with commas or slashes in WhatsApp replies.
        return [item.strip().lower() for item in text.replace("/", ",").split(",") if item.strip()]

    def _parse_int(self, text: str) -> int | None:
        # Keep radius parsing forgiving for replies like "15 km".
        digits = "".join(char for char in text if char.isdigit())
        return int(digits) if digits else None

    def _is_menu_request(self, normalized: str) -> bool:
        return normalized in {"hi", "hello", "hey", "menu", "start", "restart"}

    def _welcome_menu(self) -> OnboardingResult:
        return OnboardingResult(
            handled=True,
            response_interaction=OutboundInteraction(
                body="Welcome to Yaar. What do you want to do?",
                buttons=[
                    ReplyButton(id="buyer_start", title="Buy / Source"),
                    ReplyButton(id="supplier_start", title="Supply"),
                ],
            ),
        )
