from app.services.webhook_parser import parse_whatsapp_messages, parse_status_updates
from app.api.routes.webhooks import _filter_payload_for_staging
from app.core.config import settings


def test_parse_whatsapp_messages() -> None:
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "contacts": [{"wa_id": "919999999999", "profile": {"name": "Buyer"}}],
                            "messages": [
                                {
                                    "id": "wamid.1",
                                    "from": "919999999999",
                                    "type": "text",
                                    "text": {"body": "Need M8 stainless steel bolts 500 qty urgent"},
                                }
                            ],
                        }
                    }
                ]
            }
        ]
    }

    messages = parse_whatsapp_messages(payload)

    assert messages[0]["provider_message_id"] == "wamid.1"
    assert messages[0]["from_phone"] == "919999999999"
    assert messages[0]["body_text"].startswith("Need M8")


def test_parse_whatsapp_messages_removes_leading_plus() -> None:
    payload = {
        "entry": [{
            "changes": [{
                "value": {
                    "contacts": [{"wa_id": "+919999999999", "profile": {"name": "Buyer"}}],
                    "messages": [{"id": "wamid.plus", "from": "+919999999999", "type": "text", "text": {"body": "Need bolts"}}],
                }
            }]
        }]
    }

    message = parse_whatsapp_messages(payload)[0]

    assert message["from_phone"] == "919999999999"
    assert message["display_name"] == "Buyer"


def test_staging_payload_filter_separates_test_numbers(monkeypatch) -> None:
    monkeypatch.setattr(settings, "staging_test_numbers", "919974628189")
    payload = {
        "entry": [{
            "changes": [{
                "value": {
                    "contacts": [
                        {"wa_id": "919974628189"},
                        {"wa_id": "919999999999"},
                    ],
                    "messages": [
                        {"id": "stage", "from": "919974628189"},
                        {"id": "prod", "from": "919999999999"},
                    ],
                }
            }]
        }]
    }

    staging = _filter_payload_for_staging(payload, staging=True)
    production = _filter_payload_for_staging(payload, staging=False)

    assert staging["entry"][0]["changes"][0]["value"]["messages"] == [
        {"id": "stage", "from": "919974628189"}
    ]
    assert production["entry"][0]["changes"][0]["value"]["messages"] == [
        {"id": "prod", "from": "919999999999"}
    ]


def test_parse_status_updates() -> None:
    payload = {"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.1", "status": "delivered"}]}}]}]}

    statuses = parse_status_updates(payload)

    assert statuses == [{"provider_message_id": "wamid.1", "status": "delivered", "recipient_id": None, "raw": {"id": "wamid.1", "status": "delivered"}}]


def test_parse_location_message() -> None:
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.location",
                                    "from": "919999999999",
                                    "type": "location",
                                    "location": {"latitude": 23.0225, "longitude": 72.5714},
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    }

    messages = parse_whatsapp_messages(payload)

    assert messages[0]["message_type"] == "location"
    assert messages[0]["location"]["latitude"] == 23.0225


def test_parse_interactive_button_reply() -> None:
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.button",
                                    "from": "919999999999",
                                    "type": "interactive",
                                    "interactive": {
                                        "type": "button_reply",
                                        "button_reply": {"id": "buyer_start", "title": "Buy / Source"},
                                    },
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    }

    messages = parse_whatsapp_messages(payload)

    assert messages[0]["message_type"] == "interactive"
    assert messages[0]["body_text"] == "buyer_start"
    assert messages[0]["interactive_title"] == "Buy / Source"


def test_parse_image_media_message() -> None:
    payload = {
        "entry": [
            {
                "changes": [
                    {
                        "value": {
                            "messages": [
                                {
                                    "id": "wamid.image",
                                    "from": "919999999999",
                                    "type": "image",
                                    "image": {
                                        "id": "media-id-1",
                                        "mime_type": "image/jpeg",
                                        "caption": "Need this bolt 500 pcs",
                                    },
                                }
                            ]
                        }
                    }
                ]
            }
        ]
    }

    messages = parse_whatsapp_messages(payload)

    assert messages[0]["message_type"] == "image"
    assert messages[0]["body_text"] == "Need this bolt 500 pcs"
    assert messages[0]["media"]["id"] == "media-id-1"
    assert messages[0]["media"]["mime_type"] == "image/jpeg"
