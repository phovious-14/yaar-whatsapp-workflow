import httpx
from tenacity import retry, stop_after_attempt, wait_exponential

from app.core.config import settings
from app.core.phone import normalize_phone
from app.schemas.interaction import ListRow, ReplyButton


class WhatsAppClient:
    # Use a class-level shared AsyncClient to preserve TCP connections across requests
    _client: httpx.AsyncClient | None = None

    @classmethod
    def get_client(cls) -> httpx.AsyncClient:
        if cls._client is None or cls._client.is_closed:
            cls._client = httpx.AsyncClient(
                timeout=20,
                limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
                follow_redirects=True
            )
        return cls._client

    def __init__(self) -> None:
        # Graph API base URL is versioned so upgrades are controlled through config.
        self.base_url = f"https://graph.facebook.com/{settings.whatsapp_api_version}"

    @retry(wait=wait_exponential(min=1, max=20), stop=stop_after_attempt(3))
    async def send_text(self, to_phone: str, body: str) -> dict:
        # Free-form text works inside the WhatsApp customer-service window.
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": normalize_phone(to_phone, settings.default_country_code),
            "type": "text",
            "text": {"preview_url": False, "body": body},
        }
        client = self.get_client()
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
            "to": normalize_phone(to_phone, settings.default_country_code),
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
        client = self.get_client()
        response = await client.post(
            f"{self.base_url}/{settings.whatsapp_phone_number_id}/messages",
            headers={"Authorization": f"Bearer {settings.whatsapp_access_token}"},
            json=payload,
        )
        response.raise_for_status()
        return response.json()

    @retry(wait=wait_exponential(min=1, max=20), stop=stop_after_attempt(3))
    async def send_list(self, to_phone: str, body: str, button_text: str, rows: list[ListRow]) -> dict:
        # List messages behave like radio menus and support up to 10 visible choices.
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": normalize_phone(to_phone, settings.default_country_code),
            "type": "interactive",
            "interactive": {
                "type": "list",
                "body": {"text": body},
                "action": {
                    "button": button_text[:20],
                    "sections": [
                        {
                            "title": "Options",
                            "rows": [
                                {
                                    "id": row.id,
                                    "title": row.title[:24],
                                    **({"description": row.description[:72]} if row.description else {}),
                                }
                                for row in rows[:10]
                            ],
                        }
                    ],
                },
            },
        }
        client = self.get_client()
        response = await client.post(
            f"{self.base_url}/{settings.whatsapp_phone_number_id}/messages",
            headers={"Authorization": f"Bearer {settings.whatsapp_access_token}"},
            json=payload,
        )
        response.raise_for_status()
        return response.json()

    @retry(wait=wait_exponential(min=1, max=20), stop=stop_after_attempt(3))
    async def send_cta_url(self, to_phone: str, body: str, button_text: str, url: str) -> dict:
        # CTA URL messages open the policy in WhatsApp's in-app browser.
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": normalize_phone(to_phone, settings.default_country_code),
            "type": "interactive",
            "interactive": {
                "type": "cta_url",
                "body": {"text": body},
                "action": {
                    "name": "cta_url",
                    "parameters": {
                        "display_text": button_text[:20],
                        "url": url,
                    },
                },
            },
        }
        client = self.get_client()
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
            "to": normalize_phone(to_phone, settings.default_country_code),
            "type": "interactive",
            "interactive": {
                "type": "location_request_message",
                "body": {"type": "text", "text": body},
                "action": {"name": "send_location"},
            },
        }
        client = self.get_client()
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
            "to": normalize_phone(to_phone, settings.default_country_code),
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": language},
                "components": components,
            },
        }
        client = self.get_client()
        response = await client.post(
            f"{self.base_url}/{settings.whatsapp_phone_number_id}/messages",
            headers={"Authorization": f"Bearer {settings.whatsapp_access_token}"},
            json=payload,
        )
        response.raise_for_status()
        return response.json()

    async def send_authentication_template(
        self,
        to_phone: str,
        otp: str,
        template_name: str,
        language: str,
    ) -> dict:
        # Meta authentication templates use the code in the body and copy-code button.
        return await self.send_template(
            to_phone,
            template_name,
            language,
            [
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": otp}],
                },
                {
                    "type": "button",
                    "sub_type": "url",
                    "index": "0",
                    "parameters": [{"type": "text", "text": otp}],
                },
            ],
        )

    @retry(wait=wait_exponential(min=1, max=20), stop=stop_after_attempt(3))
    async def upsert_copy_code_authentication_template(
        self,
        template_name: str,
        languages: list[str],
        expiration_minutes: int,
    ) -> dict:
        # Authentication copy is preset by Meta; only security, expiry, and OTP button are configurable.
        payload = {
            "name": template_name,
            "languages": languages,
            "category": "AUTHENTICATION",
            "components": [
                {
                    "type": "BODY",
                    "add_security_recommendation": True,
                },
                {
                    "type": "FOOTER",
                    "code_expiration_minutes": expiration_minutes,
                },
                {
                    "type": "BUTTONS",
                    "buttons": [
                        {
                            "type": "OTP",
                            "otp_type": "COPY_CODE",
                        }
                    ],
                },
            ],
        }
        client = self.get_client()
        response = await client.post(
            f"{self.base_url}/{settings.whatsapp_business_account_id}/upsert_message_templates",
            headers={
                "Authorization": f"Bearer {settings.whatsapp_access_token}",
                "Content-Type": "application/json",
            },
            json=payload,
        )
        response.raise_for_status()
        return response.json()

    async def download_media(self, media_id: str) -> tuple[bytes, str | None, str | None]:
        # Meta media download is two-step: resolve media URL, then download the bytes.
        headers = {"Authorization": f"Bearer {settings.whatsapp_access_token}"}
        client = self.get_client()
        metadata_response = await client.get(f"{self.base_url}/{media_id}", headers=headers, timeout=30)
        metadata_response.raise_for_status()
        metadata = metadata_response.json()
        chunks: list[bytes] = []
        total = 0
        async with client.stream("GET", metadata["url"], headers=headers, timeout=30) as media_response:
            media_response.raise_for_status()
            content_length = int(media_response.headers.get("content-length") or 0)
            if content_length > settings.max_media_bytes:
                raise ValueError("WhatsApp media exceeds configured size limit")
            async for chunk in media_response.aiter_bytes():
                total += len(chunk)
                if total > settings.max_media_bytes:
                    raise ValueError("WhatsApp media exceeds configured size limit")
                chunks.append(chunk)
        return b"".join(chunks), metadata.get("mime_type"), metadata.get("filename")
