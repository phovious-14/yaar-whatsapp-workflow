import asyncio
import json

import httpx
import pytest

from app.core.config import settings
from app.services.sarvam_ai import SarvamAIService, SarvamError, normalize_language_code


def _configured(monkeypatch) -> None:
    monkeypatch.setattr(settings, "sarvam_enabled", True)
    monkeypatch.setattr(settings, "sarvam_api_key", "test-key")
    monkeypatch.setattr(settings, "sarvam_base_url", "https://api.sarvam.ai")


def test_language_aliases_are_normalized() -> None:
    assert normalize_language_code("en", allow_auto=False) == "en-IN"
    assert normalize_language_code("Hindi", allow_auto=False) == "hi-IN"
    assert normalize_language_code("gujarati", allow_auto=False) == "gu-IN"


def test_transcription_returns_original_and_english_parser_text(monkeypatch) -> None:
    _configured(monkeypatch)

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["api-subscription-key"] == "test-key"
        if request.url.path == "/speech-to-text":
            assert b'name="mode"\r\n\r\ncodemix' in await request.aread()
            return httpx.Response(
                200,
                json={
                    "transcript": "મને M8 SS304 બોલ્ટ 5,000 નંગ જોઈએ",
                    "language_code": "gu-IN",
                    "language_probability": 0.98,
                    "request_id": "stt-1",
                },
            )
        assert request.url.path == "/translate"
        translation_request = json.loads((await request.aread()).decode())
        assert translation_request["model"] == "mayura:v1"
        assert translation_request["mode"] == "code-mixed"
        assert translation_request["output_script"] == "roman"
        return httpx.Response(
            200,
            json={
                "translated_text": "I need M8 SS304 bolts, 5,000 pieces",
                "source_language_code": "gu-IN",
                "request_id": "translate-1",
            },
        )

    client = httpx.AsyncClient(
        base_url="https://api.sarvam.ai",
        transport=httpx.MockTransport(handler),
    )
    try:
        result = asyncio.run(
            SarvamAIService(client).transcribe_audio(
                b"voice-data",
                filename="voice.ogg",
                content_type="audio/ogg; codecs=opus",
            )
        )
    finally:
        asyncio.run(client.aclose())

    assert result.transcript == "મને M8 SS304 બોલ્ટ 5,000 નંગ જોઈએ"
    assert result.parser_text == "I need M8 SS304 bolts, 5,000 pieces"
    assert result.language_code == "gu-IN"
    assert result.language_probability == 0.98
    assert result.translated_for_parser is True


def test_translation_skips_provider_when_languages_match(monkeypatch) -> None:
    _configured(monkeypatch)
    result = asyncio.run(
        SarvamAIService().translate_text(
            "Need M8 bolts",
            source_language_code="en-IN",
            target_language_code="en-IN",
        )
    )
    assert result.text == "Need M8 bolts"
    assert result.translated is False


def test_translation_rejects_changed_technical_values(monkeypatch) -> None:
    _configured(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "translated_text": "मुझे M10 बोल्ट चाहिए",
                "source_language_code": "en-IN",
            },
        )

    client = httpx.AsyncClient(
        base_url="https://api.sarvam.ai",
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(SarvamError, match="m8"):
            asyncio.run(
                SarvamAIService(client).translate_text(
                    "Need M8 bolts",
                    source_language_code="en-IN",
                    target_language_code="hi-IN",
                )
            )
    finally:
        asyncio.run(client.aclose())


def test_translation_does_not_treat_ordinary_is_as_a_standard(monkeypatch) -> None:
    _configured(monkeypatch)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "translated_text": "M8 bolt is available",
                "source_language_code": "en-IN",
            },
        )

    client = httpx.AsyncClient(
        base_url="https://api.sarvam.ai",
        transport=httpx.MockTransport(handler),
    )
    try:
        result = asyncio.run(
            SarvamAIService(client).translate_text(
                "M8 bolt is in stock",
                source_language_code="en-IN",
                target_language_code="hi-IN",
            )
        )
    finally:
        asyncio.run(client.aclose())

    assert result.text == "M8 bolt is available"


def test_transcription_rejects_non_audio_content(monkeypatch) -> None:
    _configured(monkeypatch)
    with pytest.raises(ValueError, match="Unsupported audio format"):
        asyncio.run(
            SarvamAIService().transcribe_audio(
                b"not-audio",
                filename="note.txt",
                content_type="text/plain",
            )
        )


def test_provider_bad_audio_error_is_preserved_without_retry(monkeypatch) -> None:
    _configured(monkeypatch)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "invalid_audio",
                    "message": "Failed to read the uploaded audio file",
                    "request_id": "sarvam-request-1",
                }
            },
        )

    client = httpx.AsyncClient(
        base_url="https://api.sarvam.ai",
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(SarvamError) as captured:
            asyncio.run(
                SarvamAIService(client).transcribe_audio(
                    b"invalid-audio",
                    filename="voice.m4a",
                    content_type="audio/mp4",
                )
            )
    finally:
        asyncio.run(client.aclose())

    assert calls == 1
    assert captured.value.status_code == 400
    assert captured.value.provider_code == "invalid_audio"
    assert captured.value.request_id == "sarvam-request-1"
    assert captured.value.is_unreadable_audio is True
