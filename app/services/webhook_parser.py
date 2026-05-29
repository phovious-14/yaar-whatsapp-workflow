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
                phone = message.get("from")
                interactive = message.get("interactive") or {}
                button_reply = interactive.get("button_reply") or {}
                list_reply = interactive.get("list_reply") or {}
                text = (
                    message.get("text", {}).get("body")
                    or button_reply.get("id")
                    or list_reply.get("id")
                )
                location = message.get("location")
                messages.append(
                    {
                        "provider_message_id": message.get("id"),
                        "from_phone": phone,
                        "display_name": contacts_by_wa_id.get(phone),
                        "message_type": message.get("type", "unknown"),
                        "body_text": text,
                        "interactive_id": button_reply.get("id") or list_reply.get("id"),
                        "interactive_title": button_reply.get("title") or list_reply.get("title"),
                        "location": location,
                        "raw": message,
                    }
                )
    return messages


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
