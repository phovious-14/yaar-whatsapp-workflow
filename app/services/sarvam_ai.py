import asyncio
from dataclasses import dataclass
import re
from typing import Literal

import httpx
import structlog

from app.core.config import settings


logger = structlog.get_logger(__name__)

LanguageCode = Literal["auto", "unknown", "en-IN", "hi-IN", "gu-IN"]
TranscriptionMode = Literal["transcribe", "translate", "verbatim", "translit", "codemix"]

SUPPORTED_AUDIO_TYPES = {
    "audio/aac",
    "audio/amr",
    "audio/flac",
    "audio/m4a",
    "audio/mp3",
    "audio/mpeg",
    "audio/mp4",
    "audio/ogg",
    "audio/opus",
    "audio/wav",
    "audio/webm",
    "audio/x-m4a",
    "audio/x-wav",
}

_LANGUAGE_ALIASES = {
    "en": "en-IN",
    "en-in": "en-IN",
    "english": "en-IN",
    "hi": "hi-IN",
    "hi-in": "hi-IN",
    "hindi": "hi-IN",
    "gu": "gu-IN",
    "gu-in": "gu-IN",
    "gujarati": "gu-IN",
    "auto": "auto",
    "unknown": "unknown",
}


class SarvamError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider_code: str | None = None,
        provider_message: str | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.provider_code = provider_code
        self.provider_message = provider_message
        self.request_id = request_id

    @property
    def is_unreadable_audio(self) -> bool:
        if self.status_code not in {400, 415, 422}:
            return False
        message = (self.provider_message or "").casefold()
        return any(term in message for term in ("audio", "file", "decode", "read", "format"))


def _provider_error(response: httpx.Response) -> tuple[str | None, str | None, str | None]:
    try:
        payload = response.json()
    except (ValueError, TypeError):
        return None, None, response.headers.get("x-request-id")
    if not isinstance(payload, dict):
        return None, None, response.headers.get("x-request-id")
    error = payload.get("error")
    details = error if isinstance(error, dict) else payload
    code = details.get("code") or details.get("type") or payload.get("code")
    message = details.get("message") or details.get("detail") or payload.get("message")
    request_id = details.get("request_id") or payload.get("request_id") or response.headers.get("x-request-id")
    return (
        str(code)[:80] if code else None,
        str(message)[:240] if message else None,
        str(request_id)[:120] if request_id else None,
    )


@dataclass(frozen=True)
class TranslationResult:
    text: str
    source_language_code: str
    target_language_code: str
    request_id: str | None
    model: str
    translated: bool


@dataclass(frozen=True)
class InquiryTranscription:
    transcript: str
    parser_text: str
    language_code: str
    language_probability: float | None
    request_id: str | None
    model: str
    translated_for_parser: bool


def normalize_language_code(value: str | None, *, allow_auto: bool = True) -> str:
    normalized = (value or ("unknown" if allow_auto else "en-IN")).strip().lower()
    code = _LANGUAGE_ALIASES.get(normalized)
    if not code or (not allow_auto and code in {"auto", "unknown"}):
        raise ValueError("Supported languages are English, Hindi, and Gujarati")
    return code


def _technical_tokens(text: str) -> set[str]:
    tokens = set(
        re.findall(
            r"(?i)\b(?:[a-z]+\d+[a-z0-9-]*|\d[\d,]*(?:\.\d+)?|iso|din|astm|jis|bs)\b",
            text,
        )
    )
    return {token.replace(",", "").casefold() for token in tokens}


def _assert_technical_tokens_preserved(source: str, translated: str) -> None:
    source_tokens = _technical_tokens(source)
    translated_tokens = _technical_tokens(translated)
    missing = sorted(source_tokens - translated_tokens)
    if missing:
        raise SarvamError(
            "Translation changed protected technical values: " + ", ".join(missing)
        )


class SarvamAIService:
    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    @property
    def is_configured(self) -> bool:
        return settings.sarvam_enabled and bool(settings.sarvam_api_key)

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        filename: str,
        content_type: str,
        language_code: str = "unknown",
        mode: TranscriptionMode | None = None,
    ) -> InquiryTranscription:
        if not self.is_configured:
            raise SarvamError("Sarvam speech recognition is not configured")
        if not audio_bytes:
            raise ValueError("Audio file is empty")
        if len(audio_bytes) > settings.sarvam_max_audio_bytes:
            raise ValueError("Audio file exceeds the configured size limit")

        clean_type = content_type.split(";", 1)[0].strip().lower()
        if clean_type not in SUPPORTED_AUDIO_TYPES:
            raise ValueError("Unsupported audio format")

        requested_language = normalize_language_code(language_code)
        selected_mode = mode or settings.sarvam_stt_mode
        response = await self._request(
            "POST",
            "/speech-to-text",
            data={
                "model": settings.sarvam_stt_model,
                "mode": selected_mode,
                "language_code": requested_language,
                "with_timestamps": "false",
            },
            files={"file": (filename, audio_bytes, clean_type)},
        )
        payload = response.json()
        transcript = str(payload.get("transcript") or "").strip()
        if not transcript:
            raise SarvamError("Sarvam returned an empty transcript")

        detected_language = str(payload.get("language_code") or requested_language)
        probability = payload.get("language_probability")
        parser_text = transcript
        translated = selected_mode == "translate"
        translation_request_id = None
        if selected_mode != "translate" and detected_language not in {"en", "en-IN"}:
            translation = await self.translate_text(
                transcript,
                source_language_code=detected_language,
                target_language_code="en-IN",
            )
            parser_text = translation.text
            translated = translation.translated
            translation_request_id = translation.request_id

        request_id = payload.get("request_id") or translation_request_id
        logger.info(
            "sarvam_transcription_ok",
            model=settings.sarvam_stt_model,
            language_code=detected_language,
            translated_for_parser=translated,
            audio_bytes=len(audio_bytes),
        )
        return InquiryTranscription(
            transcript=transcript,
            parser_text=parser_text,
            language_code=detected_language,
            language_probability=float(probability) if probability is not None else None,
            request_id=str(request_id) if request_id else None,
            model=settings.sarvam_stt_model,
            translated_for_parser=translated,
        )

    async def translate_text(
        self,
        text: str,
        *,
        source_language_code: str,
        target_language_code: str,
    ) -> TranslationResult:
        if not self.is_configured:
            raise SarvamError("Sarvam translation is not configured")
        clean_text = text.strip()
        if not clean_text:
            raise ValueError("Text is required")
        if len(clean_text) > 2000:
            raise ValueError("Text must be 2,000 characters or fewer")

        source = normalize_language_code(source_language_code)
        target = normalize_language_code(target_language_code, allow_auto=False)
        if source == target:
            return TranslationResult(
                text=clean_text,
                source_language_code=source,
                target_language_code=target,
                request_id=None,
                model=settings.sarvam_translate_model,
                translated=False,
            )

        request_payload = {
            "input": clean_text,
            "source_language_code": "auto" if source == "unknown" else source,
            "target_language_code": target,
            "model": settings.sarvam_translate_model,
            "numerals_format": "international",
            "enable_preprocessing": True,
        }
        if settings.sarvam_translate_model == "mayura:v1":
            request_payload.update(
                {
                    "mode": settings.sarvam_translate_mode,
                    "output_script": settings.sarvam_translate_output_script,
                }
            )

        response = await self._request(
            "POST",
            "/translate",
            json=request_payload,
        )
        payload = response.json()
        translated_text = str(payload.get("translated_text") or "").strip()
        if not translated_text:
            raise SarvamError("Sarvam returned an empty translation")
        _assert_technical_tokens_preserved(clean_text, translated_text)
        resolved_source = str(payload.get("source_language_code") or source)
        logger.info(
            "sarvam_translation_ok",
            model=settings.sarvam_translate_model,
            source_language_code=resolved_source,
            target_language_code=target,
            input_chars=len(clean_text),
        )
        return TranslationResult(
            text=translated_text,
            source_language_code=resolved_source,
            target_language_code=target,
            request_id=str(payload.get("request_id")) if payload.get("request_id") else None,
            model=settings.sarvam_translate_model,
            translated=True,
        )

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        headers = {"api-subscription-key": settings.sarvam_api_key}
        client = self._client
        owns_client = client is None
        if client is None:
            client = httpx.AsyncClient(
                base_url=settings.sarvam_base_url.rstrip("/"),
                timeout=settings.sarvam_timeout_seconds,
            )
        try:
            for attempt in range(3):
                try:
                    response = await client.request(method, path, headers=headers, **kwargs)
                    if response.status_code not in {429, 500, 502, 503, 504}:
                        response.raise_for_status()
                        return response
                    if attempt == 2:
                        response.raise_for_status()
                except (httpx.TimeoutException, httpx.NetworkError, httpx.HTTPStatusError) as exc:
                    retryable = not isinstance(exc, httpx.HTTPStatusError) or (
                        exc.response.status_code in {429, 500, 502, 503, 504}
                    )
                    if not retryable or attempt == 2:
                        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
                        provider_code = provider_message = request_id = None
                        if isinstance(exc, httpx.HTTPStatusError):
                            provider_code, provider_message, request_id = _provider_error(exc.response)
                        logger.warning(
                            "sarvam_request_failed",
                            path=path,
                            status_code=status,
                            provider_code=provider_code,
                            provider_message=provider_message,
                            request_id=request_id,
                        )
                        raise SarvamError(
                            "Sarvam request failed",
                            status_code=status,
                            provider_code=provider_code,
                            provider_message=provider_message,
                            request_id=request_id,
                        ) from exc
                await asyncio.sleep(0.25 * (2**attempt))
            raise SarvamError("Sarvam request failed")
        finally:
            if owns_client:
                await client.aclose()
