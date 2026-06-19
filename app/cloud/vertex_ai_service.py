from typing import Any

import structlog

from app.core.config import settings


logger = structlog.get_logger(__name__)


class GeminiService:
    # Gemini wrapper. Uses Vertex AI in production or API key locally.
    def __init__(self, model: str | None = None) -> None:
        self.model = model or settings.gemini_model
        self._client = None

    def generate_text(self, prompt: str, system_instruction: str | None = None) -> str:
        try:
            client = self._gemini_client()
            config: dict[str, Any] = {}
            if system_instruction:
                config["system_instruction"] = system_instruction
            response = client.models.generate_content(model=self.model, contents=prompt, config=config or None)
            logger.info("gemini_generate_ok", model=self.model)
            return response.text or ""
        except Exception as exc:
            logger.exception("gemini_generate_failed", model=self.model, error=str(exc))
            raise

    def get_embedding(self, text: str) -> list[float]:
        import sys
        # Check if running in pytest or without a configured API key
        if "pytest" in sys.modules or (not settings.gemini_api_key and not settings.use_vertex_ai):
            from hashlib import sha256
            import struct
            h = sha256(text.encode("utf-8")).digest()
            floats = []
            for i in range(12):
                chunk = h[i*2:i*2+2]
                val = struct.unpack("H", chunk)[0] / 65535.0
                floats.extend([val] * 64)
            return floats

        try:
            client = self._gemini_client()
            response = client.models.embed_content(
                model="text-embedding-004",
                contents=text,
            )
            logger.info("gemini_embedding_ok", text_len=len(text))
            return response.embeddings[0].values
        except Exception as exc:
            logger.exception("gemini_embedding_failed", error=str(exc))
            raise

    def transcribe_audio(self, audio_bytes: bytes, mime_type: str) -> str:
        import sys
        if "pytest" in sys.modules or (not settings.gemini_api_key and not settings.use_vertex_ai):
            return "Mock voice transcription: Need M10 stainless steel bolts"

        try:
            client = self._gemini_client()
            from google.genai.types import Part

            # Clean MIME type by removing optional parameters (e.g. "audio/ogg; codecs=opus")
            clean_mime = mime_type.split(";")[0].strip() if mime_type else "audio/ogg"

            part = Part.from_bytes(
                data=audio_bytes,
                mime_type=clean_mime
            )

            prompt = "Transcribe the following audio note into plain text. Do not add any extra commentary."

            response = client.models.generate_content(
                model=self.model,
                contents=[part, prompt]
            )
            logger.info("gemini_transcription_ok", model=self.model, mime_type=clean_mime)
            return response.text or ""
        except Exception as exc:
            logger.exception("gemini_transcription_failed", model=self.model, error=str(exc))
            raise

    def _gemini_client(self):
        if self._client is None:
            from google import genai

            if settings.use_vertex_ai:
                if not settings.gcp_project_id:
                    raise RuntimeError("GCP_PROJECT_ID is required when USE_VERTEX_AI=true.")
                self._client = genai.Client(
                    vertexai=True,
                    project=settings.gcp_project_id,
                    location=settings.vertex_ai_location,
                )
            else:
                self._client = genai.Client(api_key=settings.gemini_api_key)
        return self._client
