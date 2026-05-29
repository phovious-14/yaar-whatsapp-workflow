import json
import mimetypes
from asyncio import to_thread

from google import genai
from google.genai import types

from app.core.config import settings
from app.prompts.inquiry_extraction import INQUIRY_EXTRACTION_SYSTEM_PROMPT
from app.prompts.quote_extraction import QUOTE_EXTRACTION_SYSTEM_PROMPT
from app.schemas.inquiry import ExtractedInquiry
from app.schemas.quote import ExtractedQuote


class AIService:
    def __init__(self) -> None:
        # One Gemini client instance is enough for all AI calls in this service object.
        self.client = genai.Client(api_key=settings.gemini_api_key)

    async def extract_inquiry(self, text: str, language_hint: str = "auto") -> ExtractedInquiry:
        # Ask Gemini to turn a messy WhatsApp buyer message into strict sourcing fields.
        prompt = "\n\n".join(
            [
                INQUIRY_EXTRACTION_SYSTEM_PROMPT,
                json.dumps({"text": text, "language_hint": language_hint}),
            ]
        )
        # Gemini returns JSON shaped like the Pydantic schema.
        response = await self._generate_json(
            model=settings.gemini_model,
            contents=prompt,
            schema=ExtractedInquiry,
        )
        return ExtractedInquiry.model_validate_json(response.text or "{}")

    async def extract_quote(self, text: str, inquiry_context: dict) -> ExtractedQuote:
        # Supplier replies are short and inconsistent, so include inquiry context while parsing.
        prompt = "\n\n".join(
            [
                QUOTE_EXTRACTION_SYSTEM_PROMPT,
                json.dumps({"reply": text, "inquiry": inquiry_context}),
            ]
        )
        response = await self._generate_json(
            model=settings.gemini_model,
            contents=prompt,
            schema=ExtractedQuote,
        )
        return ExtractedQuote.model_validate_json(response.text or "{}")

    async def transcribe_voice_note(self, audio_bytes: bytes, filename: str = "voice.ogg") -> str:
        # WhatsApp voice notes are handled as bytes with an inferred MIME type.
        mime_type = mimetypes.guess_type(filename)[0] or "audio/ogg"
        response = await to_thread(
            self.client.models.generate_content,
            model=settings.gemini_audio_model,
            contents=[
                "Transcribe this WhatsApp voice note exactly. Return only the transcript text.",
                types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
            ],
        )
        return response.text or ""

    async def parse_product_image(self, image_url: str) -> ExtractedInquiry:
        # Image support lets buyers send photos of bolts/screws instead of exact specs.
        prompt = "\n\n".join(
            [
                INQUIRY_EXTRACTION_SYSTEM_PROMPT,
                "Identify the hardware item in this image URL and extract sourcing fields.",
                image_url,
            ]
        )
        response = await self._generate_json(
            model=settings.gemini_vision_model,
            contents=prompt,
            schema=ExtractedInquiry,
        )
        return ExtractedInquiry.model_validate_json(response.text or "{}")

    async def _generate_json(self, model: str, contents: str | list, schema: type) -> types.GenerateContentResponse:
        # The SDK call is sync, so run it in a thread to avoid blocking async workers/routes.
        return await to_thread(
            self.client.models.generate_content,
            model=model,
            contents=contents,
            config={
                "temperature": 0.1,
                "response_mime_type": "application/json",
                "response_json_schema": schema.model_json_schema(),
            },
        )
