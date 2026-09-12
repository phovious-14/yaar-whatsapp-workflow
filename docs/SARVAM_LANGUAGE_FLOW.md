# Sarvam Voice And Translation Flow

Yaar uses Sarvam as a language bridge. Sarvam does not decide product specifications,
match suppliers, or route an inquiry. Those decisions remain in Yaar's existing
catalog, specification, and matching services.

## Buyer voice RFQ

1. The mobile app records a voice note for at most 30 seconds.
2. The app uploads it to `POST /api/v1/mobile/inquiries/transcribe-audio`.
3. Saaras v3 transcribes the original Hindi, Gujarati, English, or code-mixed speech.
4. Non-English speech is translated to English for Yaar's RFQ parser.
5. The app shows the original transcript and places the parser text in the editable
   request composer. The buyer reviews it before submission.
6. `POST /api/v1/mobile/inquiries` stores the original transcript as `raw_message`
   and keeps provider metadata under `metadata_json.voice_input`. The English text is
   used only to extract and validate specifications.
7. Yaar asks every required question defined by the published product schema, then
   performs coordinate and exact-capability matching as usual.

WhatsApp voice notes use the same service. If Sarvam is unavailable, the existing
Gemini transcription path remains a temporary fallback so inbound RFQs are not lost.

## Recipient translation

Authenticated app clients can call `POST /api/v1/mobile/language/translate` with:

```json
{
  "text": "Quote available for M8 SS304 bolts, 5,000 pieces",
  "source_language_code": "en-IN",
  "target_language_code": "hi-IN"
}
```

Supported product languages in the initial rollout are `en-IN`, `hi-IN`, and `gu-IN`.
The user's preference is read and updated through `/api/v1/mobile/me` as
`preferred_language`.

Translation is for human-readable prose only. Structured specification keys and
values remain canonical. Before returning a translation, Yaar verifies that technical
tokens such as `M8`, `SS304`, `DIN 933`, and quantities still exist. A changed token
causes a safe error instead of returning corrupted sourcing data.

## Configuration

Local development:

```text
SARVAM_ENABLED=true
SARVAM_API_KEY=<your key>
SARVAM_STT_MODEL=saaras:v3
SARVAM_STT_MODE=codemix
SARVAM_TRANSLATE_MODEL=mayura:v1
SARVAM_TRANSLATE_MODE=code-mixed
SARVAM_TRANSLATE_OUTPUT_SCRIPT=roman
```

Yaar uses Mayura's code-mixed Roman output for Hindi and Gujarati because it
keeps industrial identifiers such as `M8`, `SS304`, standards, and quantities
readable and unchanged. The service rejects any translation that still alters
protected technical values.

Managed deployments read `${ENVIRONMENT}-SARVAM_API_KEY` from Google Secret Manager.
Create a secret for both environments and add the API key as a version before the
next deployment:

```powershell
gcloud secrets create staging-SARVAM_API_KEY --replication-policy=automatic
gcloud secrets versions add staging-SARVAM_API_KEY --data-file=-
gcloud secrets create production-SARVAM_API_KEY --replication-policy=automatic
gcloud secrets versions add production-SARVAM_API_KEY --data-file=-
```

Do not place the real key in source control, mobile configuration, or client code.

## Failure behavior

- Invalid or oversized audio is rejected before calling Sarvam.
- `429` and transient `5xx` responses retry with short exponential backoff.
- The mobile endpoint returns a neutral retry/type-in message and does not expose
  provider internals.
- Request logs include sizes, languages, models, and status codes, but never audio,
  transcripts, translations, or API keys.
- Same-language translations skip the provider call.
