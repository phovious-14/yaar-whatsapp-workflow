from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.conversation import Conversation
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.message_log import MessageDirection, MessageLog
from app.models.quote import Quote, QuoteStatus
from app.models.supplier_delivery import SupplierDelivery, SupplierDeliveryStatus
from app.models.user import Buyer, User, UserRole
from app.schemas.inquiry import ExtractedInquiry
from app.services.ai_service import AIService
from app.services.matching import SupplierMatchingService


class InquiryWorkflowService:
    def __init__(self) -> None:
        # Compose AI extraction and supplier matching behind one workflow service.
        self.ai = AIService()
        self.matcher = SupplierMatchingService()

    async def ingest_buyer_message(self, session: AsyncSession, message: dict) -> Inquiry:
        # Buyer messages become structured inquiries after Gemini extraction.
        user = await self._get_or_create_user(session, message)
        buyer = await self._get_or_create_buyer(session, user)
        conversation = await self._get_or_create_conversation(session, user)

        text = message.get("body_text") or ""
        extracted = await self.ai.extract_inquiry(text, conversation.language)
        inquiry = await self._create_inquiry(session, buyer, conversation, text, extracted)

        session.add(
            # Store the original WhatsApp message for traceability and debugging.
            MessageLog(
                direction=MessageDirection.inbound,
                provider_message_id=message.get("provider_message_id"),
                from_phone=message.get("from_phone"),
                user_id=user.id,
                conversation_id=conversation.id,
                inquiry_id=inquiry.id,
                message_type=message.get("message_type", "text"),
                body_text=text,
                payload_json=message.get("raw", {}),
            )
        )
        await session.commit()
        return inquiry

    async def _get_or_create_user(self, session: AsyncSession, message: dict) -> User:
        # Existing users keep their role; new direct calls default to buyer.
        phone = message["from_phone"]
        user = (await session.execute(select(User).where(User.phone_e164 == phone))).scalar_one_or_none()
        if user:
            return user
        user = User(phone_e164=phone, display_name=message.get("display_name"), role=UserRole.buyer)
        session.add(user)
        await session.flush()
        return user

    async def _get_or_create_buyer(self, session: AsyncSession, user: User) -> Buyer:
        # Buyer profiles start minimal and can be enriched later.
        buyer = (await session.execute(select(Buyer).where(Buyer.user_id == user.id))).scalar_one_or_none()
        if buyer:
            return buyer
        buyer = Buyer(user_id=user.id, contact_person_name=user.display_name)
        session.add(buyer)
        await session.flush()
        return buyer

    async def _get_or_create_conversation(self, session: AsyncSession, user: User) -> Conversation:
        # Buyer conversation state tracks active inquiry and clarification flow.
        conversation = (
            await session.execute(select(Conversation).where(Conversation.user_id == user.id, Conversation.role == user.role))
        ).scalar_one_or_none()
        if conversation:
            return conversation
        conversation = Conversation(user_id=user.id, whatsapp_phone=user.phone_e164, role=user.role)
        session.add(conversation)
        await session.flush()
        return conversation

    async def _create_inquiry(
        self,
        session: AsyncSession,
        buyer: Buyer,
        conversation: Conversation,
        raw_text: str,
        extracted: ExtractedInquiry,
    ) -> Inquiry:
        # Missing required fields pause routing and trigger one WhatsApp clarification.
        status = InquiryStatus.needs_clarification if extracted.missing_fields else InquiryStatus.matching
        latitude = extracted.latitude if extracted.latitude is not None else buyer.latitude
        longitude = extracted.longitude if extracted.longitude is not None else buyer.longitude
        location_address = extracted.location_address or buyer.location_address
        location = extracted.location or buyer.default_location
        extracted_json = {
            **extracted.model_dump(),
            "latitude": latitude,
            "longitude": longitude,
            "location_address": location_address,
            "location": location,
        }
        inquiry = Inquiry(
            buyer_id=buyer.id,
            conversation_id=conversation.id,
            raw_text=raw_text,
            normalized_text=raw_text.lower().strip(),
            short_code=await self._generate_short_code(session),
            status=status,
            product_type=extracted.product_type,
            specification=extracted.specification,
            material=extracted.material,
            quantity=extracted.quantity,
            unit=extracted.unit,
            urgency=extracted.urgency,
            location=location,
            latitude=latitude,
            longitude=longitude,
            location_address=location_address,
            extraction_confidence=extracted.confidence,
            clarification_question=extracted.clarification_question,
            extracted_json=extracted_json,
            expires_at=datetime.now(UTC) + timedelta(minutes=settings.quote_expiry_minutes),
        )
        session.add(inquiry)
        await session.flush()
        conversation.active_inquiry_id = inquiry.id
        conversation.state = "awaiting_clarification" if extracted.missing_fields else "collecting_quotes"
        return inquiry

    async def create_pending_quotes(self, session: AsyncSession, inquiry: Inquiry) -> list[Quote]:
        # Each matched supplier gets a pending quote slot before the inquiry is sent.
        matches = await self.matcher.match(session, inquiry.extracted_json)
        quotes: list[Quote] = []
        for match in matches:
            if await self._supplier_is_at_capacity(session, match.supplier.id, match.supplier.max_open_requests):
                continue
            quote = Quote(
                inquiry_id=inquiry.id,
                supplier_id=match.supplier.id,
                status=QuoteStatus.pending,
                supplier_score=match.score,
                expires_at=inquiry.expires_at,
            )
            session.add(quote)
            await session.flush()
            delivery = SupplierDelivery(
                inquiry_id=inquiry.id,
                supplier_id=match.supplier.id,
                quote_id=quote.id,
                short_code=inquiry.short_code or await self._generate_short_code(session),
                status=SupplierDeliveryStatus.pending,
                supplier_score=match.score,
                match_reasons={"reasons": match.reasons},
            )
            session.add(delivery)
            await session.flush()
            quote.supplier_delivery_id = delivery.id
            quotes.append(quote)
        inquiry.status = InquiryStatus.routed if quotes else InquiryStatus.needs_clarification
        await session.commit()
        return quotes

    async def _generate_short_code(self, session: AsyncSession) -> str:
        # Human-readable request code that suppliers can include in replies.
        while True:
            code = f"YQ-{uuid4().hex[:6].upper()}"
            exists = (await session.execute(select(Inquiry.id).where(Inquiry.short_code == code))).scalar_one_or_none()
            if not exists:
                return code

    async def _supplier_is_at_capacity(
        self,
        session: AsyncSession,
        supplier_id: str,
        max_open_requests: int | None,
    ) -> bool:
        limit = max_open_requests or settings.supplier_max_open_requests
        open_count = (
            await session.execute(
                select(func.count(SupplierDelivery.id)).where(
                    SupplierDelivery.supplier_id == supplier_id,
                    SupplierDelivery.status.in_([SupplierDeliveryStatus.pending, SupplierDeliveryStatus.sent]),
                )
            )
        ).scalar_one()
        return open_count >= limit
