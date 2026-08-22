from app.services.webhook_parser import parse_whatsapp_messages, parse_status_updates
from app.api.routes.webhooks import _filter_payload_events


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


def test_routing_filter_dual_delivers_statuses_and_quarantines_messages() -> None:
    payload = {
        "entry": [{
            "changes": [{
                "value": {
                    "messages": [
                        {"id": "active", "from": "919000000001"},
                        {"id": "held", "from": "919000000002"},
                        {"id": "prod", "from": "919000000003"},
                    ],
                    "statuses": [
                        {"id": "stage-status", "recipient_id": "919000000001"},
                        {"id": "held-status", "recipient_id": "919000000002"},
                        {"id": "prod-status", "recipient_id": "919000000003"},
                    ],
                }
            }]
        }]
    }

    staging = _filter_payload_events(
        payload,
        message_numbers={"919000000001"},
        status_numbers={"919000000001", "919000000002"},
    )
    quarantined = _filter_payload_events(
        payload,
        message_numbers={"919000000002"},
        status_numbers=set(),
    )
    production = _filter_payload_events(
        payload,
        message_numbers={"919000000001", "919000000002"},
        invert_messages=True,
        include_all_statuses=True,
    )

    staging_value = staging["entry"][0]["changes"][0]["value"]
    held_value = quarantined["entry"][0]["changes"][0]["value"]
    production_value = production["entry"][0]["changes"][0]["value"]
    assert [item["id"] for item in staging_value["messages"]] == ["active"]
    assert [item["id"] for item in staging_value["statuses"]] == ["stage-status", "held-status"]
    assert [item["id"] for item in held_value["messages"]] == ["held"]
    assert [item["id"] for item in production_value["messages"]] == ["prod"]
    assert len(production_value["statuses"]) == 3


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
