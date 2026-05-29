import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from app.core.config import settings
from app.schemas.interaction import ReplyButton


class WhatsAppClient:
    def __init__(self) -> None:
        # Graph API base URL is versioned so upgrades are controlled through config.
        self.base_url = f"https://graph.facebook.com/{settings.whatsapp_api_version}"

    @retry(wait=wait_exponential(min=1, max=20), stop=stop_after_attempt(3))
    async def send_text(self, to_phone: str, body: str) -> dict:
        # Free-form text works inside the WhatsApp customer-service window.
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_phone,
            "type": "text",
            "text": {"preview_url": False, "body": body},
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"{self.base_url}/{settings.whatsapp_phone_number_id}/messages",
                headers={"Authorization": f"Bearer {settings.whatsapp_access_token}"},
                json=payload,
            )
            response.raise_for_status()
            return response.json()

    @retry(wait=wait_exponential(min=1, max=20), stop=stop_after_attempt(3))
    async def send_reply_buttons(self, to_phone: str, body: str, buttons: list[ReplyButton]) -> dict:
        # Reply buttons reduce typed errors for short choices like Buy/Supply.
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_phone,
            "type": "interactive",
            "interactive": {
                "type": "button",
                "body": {"text": body},
                "action": {
                    "buttons": [
                        {"type": "reply", "reply": {"id": button.id, "title": button.title}}
                        for button in buttons[:3]
                    ]
                },
            },
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"{self.base_url}/{settings.whatsapp_phone_number_id}/messages",
                headers={"Authorization": f"Bearer {settings.whatsapp_access_token}"},
                json=payload,
            )
            response.raise_for_status()
            return response.json()

    @retry(wait=wait_exponential(min=1, max=20), stop=stop_after_attempt(3))
    async def request_location(self, to_phone: str, body: str) -> dict:
        # Ask a user to share GPS so Yaar can match nearby suppliers faster.
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_phone,
            "type": "interactive",
            "interactive": {
                "type": "location_request_message",
                "body": {"type": "text", "text": body},
                "action": {"name": "send_location"},
            },
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"{self.base_url}/{settings.whatsapp_phone_number_id}/messages",
                headers={"Authorization": f"Bearer {settings.whatsapp_access_token}"},
                json=payload,
            )
            response.raise_for_status()
            return response.json()

    @retry(wait=wait_exponential(min=1, max=20), stop=stop_after_attempt(3))
    async def send_template(self, to_phone: str, template_name: str, language: str, components: list[dict]) -> dict:
        # Templates are required for outbound messages outside the service window.
        payload = {
            "messaging_product": "whatsapp",
            "to": to_phone,
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": language},
                "components": components,
            },
        }
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.post(
                f"{self.base_url}/{settings.whatsapp_phone_number_id}/messages",
                headers={"Authorization": f"Bearer {settings.whatsapp_access_token}"},
                json=payload,
            )
            response.raise_for_status()
            return response.json()
