from app.services.webhook_parser import parse_whatsapp_messages, parse_status_updates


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
