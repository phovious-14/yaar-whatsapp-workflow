import asyncio
from app.agentic.actions import InquiryState
from app.agentic.router_agent import MessageIntent, MessageRouterAgent, RouterAgentInput, ROUTER_INSTRUCTION


def classify(message_text: str, **kwargs) -> MessageIntent:
    request = RouterAgentInput(message_text=message_text, **kwargs)
    return asyncio.run(MessageRouterAgent().classify(request)).intent


def test_router_detects_greeting() -> None:
    assert classify("hi") == MessageIntent.greeting


def test_router_detects_help() -> None:
    assert classify("help") == MessageIntent.help
    assert classify("language") == MessageIntent.help


def test_router_detects_feedback() -> None:
    assert classify("I have feedback about Yaar") == MessageIntent.feedback


def test_router_detects_cancel() -> None:
    assert classify("cancel") == MessageIntent.cancel


def test_router_detects_switch_role() -> None:
    assert classify("switch to supplier") == MessageIntent.switch_role


def test_router_detects_new_buyer_inquiry() -> None:
    assert classify("Need M8 SS bolts 500 pcs near Odhav") == MessageIntent.new_inquiry


def test_router_detects_new_buyer_inquiry_without_buy_verbs() -> None:
    assert classify("M8 bolt, 20 piece") == MessageIntent.new_inquiry
    assert classify("10 Layer FR4 PCB") == MessageIntent.new_inquiry


def test_router_detects_unknown_product_inquiry() -> None:
    assert classify("Need abrasives") == MessageIntent.new_inquiry
    assert classify("Need abrasives 500 pcs near Odhav") == MessageIntent.new_inquiry


def test_router_detects_supplier_quote_response() -> None:
    assert classify("Rs 10 per pc ready stock", role="supplier") == MessageIntent.supplier_quote_response


def test_router_detects_supplier_eta_response() -> None:
    assert classify("today", role="supplier") == MessageIntent.supplier_quote_response


def test_router_detects_clarification_answer_in_missing_specs_state() -> None:
    assert (
        classify("M8", current_state=InquiryState.missing_specs)
        == MessageIntent.clarification_answer
    )


def test_router_treats_media_as_possible_inquiry() -> None:
    request = RouterAgentInput(message_type="image", message_text=None)

    output = asyncio.run(MessageRouterAgent().classify(request))

    assert output.intent == MessageIntent.new_inquiry


def test_router_returns_unknown_for_low_signal_text() -> None:
    output = asyncio.run(MessageRouterAgent().classify(RouterAgentInput(message_text="ok")))

    assert output.intent == MessageIntent.unknown
    assert output.confidence < 0.5


def test_router_instruction_mentions_no_side_effects() -> None:
    assert "Do not create inquiries" in ROUTER_INSTRUCTION
    assert "Return strict JSON" in ROUTER_INSTRUCTION
