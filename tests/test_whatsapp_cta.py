import asyncio
from unittest.mock import MagicMock

from app.schemas.interaction import OutboundInteraction, ReplyButton
from app.services.outbox import queue_workflow_responses
from app.services.whatsapp_client import WhatsAppClient
from app.services.workflow_orchestrator import OutboundMessage, WorkflowResult


class FakeResponse:
    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict:
        return {"messages": [{"id": "wamid.cta"}]}


class FakeHttpClient:
    def __init__(self) -> None:
        self.request: dict | None = None

    async def post(self, url: str, **kwargs) -> FakeResponse:
        self.request = {"url": url, **kwargs}
        return FakeResponse()


def test_send_cta_url_uses_meta_interactive_payload(monkeypatch) -> None:
    fake = FakeHttpClient()
    monkeypatch.setattr(WhatsAppClient, "get_client", classmethod(lambda cls: fake))

    result = asyncio.run(
        WhatsAppClient().send_cta_url(
            "919999999999",
            "Review privacy",
            "View Privacy Policy",
            "https://www.yaar.buzz/privacy-policy",
        )
    )

    assert result["messages"][0]["id"] == "wamid.cta"
    payload = fake.request["json"]
    assert payload["type"] == "interactive"
    assert payload["interactive"]["type"] == "cta_url"
    assert payload["interactive"]["action"] == {
        "name": "cta_url",
        "parameters": {
            "display_text": "View Privacy Policy",
            "url": "https://www.yaar.buzz/privacy-policy",
        },
    }


def test_managed_outbox_preserves_cta_before_consent_buttons() -> None:
    session = MagicMock()
    workflow = WorkflowResult(
        handled=True,
        extra_outbound_messages=[
            OutboundMessage(
                to_phone="919999999999",
                body="Review privacy",
                interaction=OutboundInteraction(
                    body="Review privacy",
                    cta_url="https://www.yaar.buzz/privacy-policy",
                    cta_label="View Privacy Policy",
                ),
            )
        ],
        response_interaction=OutboundInteraction(
            body="Please agree",
            buttons=[ReplyButton(id="privacy_agree", title="Agree & Continue")],
        ),
    )

    queue_workflow_responses(
        session,
        workflow,
        from_phone="919999999999",
        source_message_id="wamid.inbound",
    )

    cta_item = session.add.call_args_list[0].args[0]
    consent_item = session.add.call_args_list[1].args[0]
    assert cta_item.message_kind == "interactive_cta_url"
    assert cta_item.payload_json["cta_url"] == "https://www.yaar.buzz/privacy-policy"
    assert consent_item.message_kind == "interactive_buttons"
    assert consent_item.payload_json["buttons"][0]["id"] == "privacy_agree"


def test_authentication_template_uses_meta_copy_code_schema(monkeypatch) -> None:
    fake = FakeHttpClient()
    monkeypatch.setattr(WhatsAppClient, "get_client", classmethod(lambda cls: fake))

    asyncio.run(
        WhatsAppClient().upsert_copy_code_authentication_template(
            "yaar_login_otp",
            ["en_US"],
            5,
        )
    )

    payload = fake.request["json"]
    assert payload["category"] == "AUTHENTICATION"
    assert payload["languages"] == ["en_US"]
    assert payload["components"] == [
        {"type": "BODY", "add_security_recommendation": True},
        {"type": "FOOTER", "code_expiration_minutes": 5},
        {
            "type": "BUTTONS",
            "buttons": [{"type": "OTP", "otp_type": "COPY_CODE"}],
        },
    ]


def test_authentication_message_fills_body_and_copy_button(monkeypatch) -> None:
    fake = FakeHttpClient()
    monkeypatch.setattr(WhatsAppClient, "get_client", classmethod(lambda cls: fake))

    asyncio.run(
        WhatsAppClient().send_authentication_template(
            "919999999999",
            "123456",
            "yaar_login_otp",
            "en_US",
        )
    )

    components = fake.request["json"]["template"]["components"]
    assert components[0]["parameters"][0]["text"] == "123456"
    assert components[1] == {
        "type": "button",
        "sub_type": "url",
        "index": "0",
        "parameters": [{"type": "text", "text": "123456"}],
    }
