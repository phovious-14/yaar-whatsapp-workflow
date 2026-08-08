from app.core.config import settings
from app.core.phone import normalize_phone


def parse_whatsapp_messages(payload: dict) -> list[dict]:
    # Normalize Meta's nested webhook shape into simple message dictionaries.
    messages: list[dict] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            contacts_by_wa_id = {
                contact.get("wa_id"): contact.get("profile", {}).get("name")
                for contact in value.get("contacts", [])
            }
            for message in value.get("messages", []):
                raw_phone = message.get("from")
                phone = normalize_phone(raw_phone, settings.default_country_code) if raw_phone else None
                interactive = message.get("interactive") or {}
                button_reply = interactive.get("button_reply") or {}
                list_reply = interactive.get("list_reply") or {}
                text = (
                    message.get("text", {}).get("body")
                    or button_reply.get("id")
                    or list_reply.get("id")
                )
                location = message.get("location")
                media = _extract_media(message)
                messages.append(
                    {
                        "provider_message_id": message.get("id"),
                        "from_phone": phone,
                        "display_name": contacts_by_wa_id.get(raw_phone),
                        "message_type": message.get("type", "unknown"),
                        "body_text": text or (media or {}).get("caption"),
                        "interactive_id": button_reply.get("id") or list_reply.get("id"),
                        "interactive_title": button_reply.get("title") or list_reply.get("title"),
                        "location": location,
                        "media": media,
                        "raw": message,
                    }
                )
    return messages


def _extract_media(message: dict) -> dict | None:
    # WhatsApp sends media metadata inside a field named after the message type.
    message_type = message.get("type")
    if message_type not in {"image", "document", "audio", "voice"}:
        return None
    media_payload = message.get(message_type) or message.get("audio") or {}
    media_id = media_payload.get("id")
    if not media_id:
        return None
    return {
        "id": media_id,
        "type": message_type,
        "mime_type": media_payload.get("mime_type"),
        "filename": media_payload.get("filename"),
        "caption": media_payload.get("caption"),
        "sha256": media_payload.get("sha256"),
    }


def parse_status_updates(payload: dict) -> list[dict]:
    # Delivery/read/failed statuses arrive separately from inbound text messages.
    statuses: list[dict] = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            value = change.get("value", {})
            for status in value.get("statuses", []):
                statuses.append(
                    {
                        "provider_message_id": status.get("id"),
                        "status": status.get("status"),
                        "recipient_id": status.get("recipient_id"),
                        "raw": status,
                    }
                )
    return statuses
