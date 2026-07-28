import asyncio

from app.agentic.actions import AgentAction, InquiryState, allowed_action_names, is_action_allowed
from app.agentic.runtime import AgenticWorkflowRuntime
from app.agentic.schemas import AgentContext
from app.core.config import settings


def get_test_screws_template():
    from app.agentic.spec_templates import ProductTemplate, SpecField
    return ProductTemplate(
        category_key="fasteners",
        product_key="screws",
        label="Screws",
        aliases=["screw", "screws", "fastener screw"],
        required_fields=["subcategory", "diameter", "length", "material", "quantity"],
        optional_fields=[],
        fields=[
            SpecField(key="subcategory", label="Screw Type", question="What type of screw do you need?", options=["Wood Screw", "Machine Screw", "Self Tapping Screw", "Self Drilling Screw", "Drywall Screw", "Chipboard Screw", "Concrete Screw", "Roofing Screw", "Lag Screw", "Security Screw", "Sheet Metal Screw", "Set Screw"]),
            SpecField(key="diameter", label="Diameter / Size", question="What screw diameter or size do you need?", options=["M1", "M1.2", "M1.6", "M2", "M2.5", "M3", "M4", "M5", "M6", "M8", "M10", "M12", "6", "8", "10", "12", "14"]),
            SpecField(key="length", label="Length", question="What screw length do you need?", options=["4mm", "6mm", "8mm", "10mm", "12mm", "16mm", "20mm", "25mm", "30mm", "40mm", "50mm", "60mm", "75mm", "100mm", "150mm", "200mm"]),
            SpecField(key="material", label="Material", question="Which screw material do you need?", options=["Mild Steel", "Carbon Steel", "SS201", "SS304", "SS316", "Brass", "Copper", "Aluminum", "Titanium", "Nylon"]),
            SpecField(key="quantity", label="Quantity", question="How many pieces do you need?", options=[])
        ]
    )


def test_missing_specs_blocks_supplier_routing() -> None:
    assert is_action_allowed(InquiryState.missing_specs, AgentAction.ask_missing_spec)
    assert not is_action_allowed(InquiryState.missing_specs, AgentAction.route_inquiry_to_suppliers)


def test_ready_to_route_allows_supplier_fanout() -> None:
    assert is_action_allowed(InquiryState.ready_to_route, AgentAction.find_relevant_suppliers)
    assert is_action_allowed(InquiryState.ready_to_route, AgentAction.route_inquiry_to_suppliers)


def test_allowed_action_names_are_prompt_safe_strings() -> None:
    names = allowed_action_names(InquiryState.waiting_for_quotes)

    assert "parse_supplier_quote" in names
    assert "route_inquiry_to_suppliers" not in names


def test_runtime_is_inactive_when_feature_flag_off(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", False)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(phone_e164="919999999999", current_state=InquiryState.registered)

    result = asyncio.run(runtime.run(context, "Need screws"))

    assert result.handled is False
    assert result.observations == []


def test_runtime_uses_state_machine_when_feature_flag_on(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(phone_e164="919999999999", current_state=InquiryState.closed)

    result = asyncio.run(runtime.run(context, "Need screws"))

    assert result.handled is True
    assert result.observations[0].status == "blocked"
    assert "terminal" in result.observations[0].error


def test_runtime_includes_router_observation_when_enabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    from app.agentic.inquiry_extractor import InquiryExtractorAgent
    from app.agentic.spec_templates import ProductSpecCatalog
    extractor = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([get_test_screws_template()]))
    runtime = AgenticWorkflowRuntime(inquiry_extractor=extractor)
    context = AgentContext(phone_e164="919999999999", current_state=InquiryState.registered)

    result = asyncio.run(runtime.run(context, "Need Machine Screw M6 SS304 500 pcs"))

    assert result.handled is True
    assert result.observations[0].output_json["router"]["intent"] == "new_inquiry"
    assert result.observations[0].output_json["inquiry_intake"]["extraction"]["product_key"] == "screws"
    assert result.observations[0].output_json["inquiry_intake"]["missing_spec_plan"]["next_field"] == "length"
    assert "supplier_matches" not in result.observations[0].output_json


def test_runtime_marks_supplier_matching_as_db_required_for_ready_inquiry(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    from app.agentic.inquiry_extractor import InquiryExtractorAgent
    from app.agentic.spec_templates import ProductSpecCatalog
    extractor = InquiryExtractorAgent(catalog=ProductSpecCatalog.from_templates([get_test_screws_template()]))
    runtime = AgenticWorkflowRuntime(inquiry_extractor=extractor)
    context = AgentContext(phone_e164="919999999999", current_state=InquiryState.registered)

    result = asyncio.run(runtime.run(context, "Need Machine Screw M6 x 25 SS304 500 pcs near Odhav"))

    assert result.handled is True
    supplier_matching = result.observations[0].output_json["supplier_matching"]
    assert supplier_matching["status"] == "db_required"
    assert "verified supplier rows" in supplier_matching["reason"]


def test_runtime_includes_supplier_quote_parse_for_supplier_reply(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(
        phone_e164="919824001111",
        current_state=InquiryState.waiting_for_quotes,
        active_inquiry_id="inq-1",
        role="supplier",
        metadata={"supplier_id": "sup-1"},
    )

    result = asyncio.run(runtime.run(context, "Rs 10 per pc ready stock ETA today MOQ 100"))

    assert result.handled is True
    parsed = result.observations[0].output_json["supplier_quote_parse"]
    assert parsed["response_type"] == "quote"
    assert parsed["price"] == 10
    assert parsed["missing_fields"] == []


def test_runtime_includes_buyer_quote_summary_when_quote_history_exists(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(
        phone_e164="919824001111",
        current_state=InquiryState.waiting_for_quotes,
        active_inquiry_id="YQ-1",
        role="supplier",
        metadata={
            "supplier_id": "sup-latest",
            "product_label": "bolts",
            "parsed_quotes": [
                {
                    "quote_id": "q1",
                    "supplier_id": "sup-1",
                    "response_type": "quote",
                    "price": 11,
                    "currency": "INR",
                    "unit": "piece",
                    "availability": "in_stock",
                    "eta_text": "2 hours",
                    "eta_hours": 2,
                    "minimum_order_qty": 50,
                    "confidence": 0.9,
                }
            ],
        },
    )

    result = asyncio.run(runtime.run(context, "Rs 10 per pc ready stock ETA today MOQ 100"))

    summary = result.observations[0].output_json["buyer_quote_summary"]
    assert summary["product_label"] == "bolts"
    assert summary["cheapest_option_number"] == 1
    assert summary["fastest_option_number"] == 1
    assert "Available supplier options" in summary["summary_text"]


def test_runtime_includes_recovery_observation_when_metadata_present(monkeypatch) -> None:
    monkeypatch.setattr(settings, "agentic_workflow_enabled", True)
    runtime = AgenticWorkflowRuntime()
    context = AgentContext(
        phone_e164="system",
        current_state=InquiryState.waiting_for_quotes,
        metadata={
            "recovery": {
                "now": "2026-06-09T12:00:00Z",
                "inquiries": [
                    {
                        "inquiry_id": "inq-1",
                        "state": "waiting_for_quotes",
                        "expires_at": "2026-06-09T11:59:00Z",
                    }
                ],
            }
        },
    )

    result = asyncio.run(runtime.run(context, None))

    recovery = result.observations[0].output_json["recovery"]
    assert recovery["checked_counts"]["inquiries"] == 1
    assert recovery["decisions"][0]["decision_type"] == "expire_inquiry"


def test_research_agent_get_specification_cached() -> None:
    from unittest.mock import AsyncMock, MagicMock
    from app.agentic.research_agent import HardwareResearchAgent
    from app.models.product_spec import ProductSpecification

    agent = HardwareResearchAgent()
    session = AsyncMock()

    mock_row = ProductSpecification(
        category_key="fasteners",
        product_key="bolts",
        product_name="Bolts",
        aliases=["bolt"],
        required_fields=["diameter", "length"],
        fields=[
            {"key": "diameter", "label": "Diameter", "question": "What size?", "options": []},
            {"key": "length", "label": "Length", "question": "What length?", "options": []}
        ]
    )

    session.execute.return_value = MagicMock(scalar_one_or_none=lambda: mock_row)

    spec = asyncio.run(agent.get_specification(session, "bolts"))
    assert spec is not None
    assert spec.product_key == "bolts"
    assert spec.required_fields == ["diameter", "length"]
    assert len(spec.fields) == 2
    assert spec.fields[0].key == "diameter"


def test_quantity_only_catalog_row_requires_product_specification() -> None:
    from app.agentic.research_agent import HardwareResearchAgent
    from app.models.product_spec import ProductSpecification

    row = ProductSpecification(
        category_key="imported",
        product_key="unknown_tool",
        product_name="Unknown Tool",
        aliases=["unknown tool"],
        required_fields=["quantity"],
        fields=[
            {
                "key": "quantity",
                "label": "Quantity",
                "question": "How many pieces do you need?",
                "options": [],
            }
        ],
    )

    template = HardwareResearchAgent()._template_from_row(row)

    assert template.required_fields == ["specification", "quantity"]
    assert template.fields[0].key == "specification"
    assert "size, material, grade, model" in template.fields[0].question


def test_fastener_research_fallback_is_not_quantity_only() -> None:
    from unittest.mock import AsyncMock, MagicMock, patch

    from app.agentic.research_agent import HardwareResearchAgent

    session = AsyncMock()
    session.execute.return_value = MagicMock(scalar_one_or_none=lambda: None)

    with patch("app.agentic.research_agent.is_live_agent_enabled", return_value=False):
        template = asyncio.run(
            HardwareResearchAgent()._research_new_product_spec(
                session,
                "rivets",
                category_key="fasteners",
            )
        )

    assert template.category_key == "fasteners"
    assert template.required_fields == [
        "type_or_standard",
        "size",
        "material",
        "quantity",
    ]
    assert template.fields[0].question == "What fastener type or standard do you need?"


def test_research_agent_adjusts_specification() -> None:
    from unittest.mock import AsyncMock, MagicMock
    from app.agentic.research_agent import HardwareResearchAgent
    from app.models.product_spec import ProductSpecification

    agent = HardwareResearchAgent()
    session = AsyncMock()

    mock_row = ProductSpecification(
        category_key="fasteners",
        product_key="bolts",
        product_name="Bolts",
        required_fields=["diameter"],
        fields=[{"key": "diameter", "label": "Diameter", "question": "What size?"}]
    )
    session.execute.return_value = MagicMock(scalar_one_or_none=lambda: mock_row)

    asyncio.run(agent.adjust_specification_for_inquiry(session, "bolts", ["diameter", "finish"]))

    assert "finish" in mock_row.required_fields
    assert len(mock_row.fields) == 2
    assert mock_row.fields[1]["key"] == "finish"
    assert mock_row.fields[1]["question"] == "What finish do you need?"


def test_research_agent_import_external_source() -> None:
    from unittest.mock import AsyncMock, MagicMock
    from app.agentic.research_agent import HardwareResearchAgent
    from app.models.product_spec import ProductSpecification

    agent = HardwareResearchAgent()
    session = AsyncMock()
    session.add = MagicMock()

    session.execute.return_value = MagicMock(scalar_one_or_none=lambda: None)

    source_data = {
        "categories": {
            "fasteners": {
                "products": {
                    "anchors": {
                        "label": "Anchors",
                        "aliases": ["anchor"],
                        "required_fields": ["size", "quantity"],
                        "fields": [
                            {"key": "size", "label": "Size", "question": "What size?"},
                            {"key": "quantity", "label": "Quantity", "question": "How many?"}
                        ]
                    }
                }
            }
        }
    }

    asyncio.run(agent.import_specifications_from_external_source(session, source_data))

    assert session.add.called
    added_row = session.add.call_args[0][0]
    assert isinstance(added_row, ProductSpecification)
    assert added_row.product_key == "anchors"
    assert added_row.required_fields == ["size", "quantity"]


def test_orchestrator_parses_formatted_spec() -> None:
    from app.services.workflow_orchestrator import WorkflowOrchestrator

    service = WorkflowOrchestrator()

    assert service._parse_formatted_spec("finish: zinc plated") == ("finish", "zinc plated")
    assert service._parse_formatted_spec("thread = coarse") == ("thread", "coarse")
    assert service._parse_formatted_spec("hello") is None


def test_orchestrator_handles_user_formatted_spec_reply() -> None:
    from unittest.mock import AsyncMock, MagicMock
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    from app.models.user import Buyer, User
    from app.models.conversation import Conversation
    from app.models.inquiry import Inquiry, InquiryStatus
    from app.models.product_spec import ProductSpecification

    service = WorkflowOrchestrator()
    session = AsyncMock()

    user = User(phone="919999999999", name="Krishn")
    buyer = Buyer(
        id="buyer-1",
        user_id="user-1",
        metadata_json={"gps": {"latitude": 23.02, "longitude": 72.57}},
    )
    conversation = Conversation(user_id="user-1", current_state=InquiryStatus.ready_to_route.value)
    inquiry = Inquiry(
        id="inq-123",
        status=InquiryStatus.ready_to_route,
        structured_json={"diameter": "M8", "quantity": 100},
        metadata_json={"product_key": "bolts", "product_name": "Bolts"}
    )

    service._get_active_inquiry = AsyncMock(return_value=inquiry)
    service._ensure_buyer = AsyncMock(return_value=buyer)

    mock_row = ProductSpecification(
        category_key="fasteners",
        product_key="bolts",
        product_name="Bolts",
        required_fields=["diameter"],
        fields=[{"key": "diameter", "label": "Diameter", "question": "What size?"}]
    )

    session.execute.return_value = MagicMock(scalar_one_or_none=lambda: mock_row)

    message = {"body_text": "finish: black oxide", "from_phone": "919999999999"}

    result = asyncio.run(service._handle_buyer_inquiry(session, user, conversation, message))

    assert inquiry.structured_json["finish"] == "black oxide"
    assert "finish" in mock_row.required_fields
    assert result.handled is True
    assert "Finish: black oxide" in result.response_interaction.body


def test_orchestrator_buyer_missing_spec_loop_guard() -> None:
    from unittest.mock import AsyncMock, MagicMock
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    from app.models.user import User, Buyer
    from app.models.conversation import Conversation
    from app.models.inquiry import Inquiry, InquiryStatus
    from app.models.product_spec import ProductSpecification

    service = WorkflowOrchestrator()
    session = AsyncMock()

    user = User(phone="919999999999")
    user.language = "en"
    buyer = Buyer(user_id="user-1")
    conversation = Conversation(
        user_id="user-1",
        current_state=InquiryStatus.missing_specs.value,
        metadata_json={"next_field": "diameter", "attempts": 2}
    )
    inquiry = Inquiry(
        id="inq-123",
        status=InquiryStatus.missing_specs,
        raw_message="Need bolts",
        structured_json={},
        metadata_json={"product_key": "bolts"}
    )

    service._get_active_inquiry = AsyncMock(return_value=inquiry)

    # Mock count execute and get_all_specifications execute dynamically returning the bolts template
    count_res = MagicMock()
    count_res.scalar.return_value = 1
    
    mock_row = ProductSpecification(
        category_key="fasteners",
        product_key="bolts",
        product_name="Bolts",
        required_fields=["diameter"],
        fields=[{"key": "diameter", "label": "Diameter", "question": "What size?"}]
    )
    rows_res = MagicMock()
    rows_res.scalars.return_value.all.return_value = [mock_row]

    async def mock_execute(stmt, *args, **kwargs):
        if "count" in str(stmt).lower():
            return count_res
        return rows_res

    session.execute.side_effect = mock_execute

    result = asyncio.run(service._apply_missing_spec_answer(
        session, user, buyer, conversation, inquiry, "unknown"
    ))

    assert inquiry.status == InquiryStatus.human_review
    assert conversation.current_state == InquiryStatus.human_review.value
    assert "trouble understanding this detail" in result.response_text


def test_orchestrator_supplier_quote_invalid_input_loop_guard() -> None:
    from unittest.mock import AsyncMock, MagicMock
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    from app.models.user import User, Supplier
    from app.models.conversation import Conversation
    from app.models.inquiry import Inquiry, InquiryStatus
    from app.models.supplier_delivery import InquirySupplierRoute

    service = WorkflowOrchestrator()
    session = AsyncMock()

    user = User(phone="919876543210")
    user.language = "en"
    supplier = Supplier(id="sup-1", user_id="user-1")
    conversation = Conversation(
        user_id="user-1",
        current_state="quoting_price_YQ-ABC",
        metadata_json={"quoting_code": "YQ-ABC", "quoting_action": "price", "attempts": 2}
    )
    route = InquirySupplierRoute(inquiry_id="inq-1", supplier_id="sup-1", status="sent")
    inquiry = Inquiry(id="inq-1", status=InquiryStatus.waiting_for_quotes, structured_json={})

    service._ensure_supplier = AsyncMock(return_value=supplier)
    service._find_supplier_route_for_reply = AsyncMock(return_value=route)
    session.get.return_value = inquiry

    message = {"body_text": "five hundred rupees"}

    result = asyncio.run(service._handle_supplier_quote_input(session, user, conversation, message))

    assert conversation.current_state == "registered"
    assert "draft was discarded" in result.response_text


def test_orchestrator_ready_to_route_invalid_spec_warning() -> None:
    from unittest.mock import AsyncMock, MagicMock
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    from app.models.user import User, Buyer
    from app.models.conversation import Conversation
    from app.models.inquiry import Inquiry, InquiryStatus

    service = WorkflowOrchestrator()
    session = AsyncMock()

    user = User(phone="919999999999", name="Krishn")
    user.language = "en"
    buyer = Buyer(
        id="buyer-1",
        user_id="user-1",
        metadata_json={"gps": {"latitude": 23.02, "longitude": 72.57}},
    )
    conversation = Conversation(user_id="user-1", current_state=InquiryStatus.ready_to_route.value)
    inquiry = Inquiry(
        id="inq-123",
        status=InquiryStatus.ready_to_route,
        structured_json={"diameter": "M8", "quantity": 100},
        metadata_json={"product_key": "bolts", "product_name": "Bolts"}
    )

    service._ensure_buyer = AsyncMock(return_value=buyer)
    service._get_active_inquiry = AsyncMock(return_value=inquiry)

    message = {"body_text": "finish black oxide", "from_phone": "919999999999"}

    result = asyncio.run(service._handle_buyer_inquiry(session, user, conversation, message))

    assert result.handled is True
    assert "I didn't understand that format" in result.response_interaction.body


def test_orchestrator_edit_inquiry_formatted_spec() -> None:
    from unittest.mock import AsyncMock, MagicMock
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    from app.models.user import User
    from app.models.conversation import Conversation
    from app.models.inquiry import Inquiry, InquiryStatus
    from app.models.product_spec import ProductSpecification

    service = WorkflowOrchestrator()
    session = AsyncMock()

    user = User(phone="919999999999")
    user.language = "en"
    conversation = Conversation(user_id="user-1", current_state="editing_inquiry")
    inquiry = Inquiry(
        id="inq-123",
        status=InquiryStatus.missing_specs,
        structured_json={"diameter": "M8", "length": "30mm", "material": "SS304", "quantity": 100},
        metadata_json={"product_key": "bolts", "product_name": "Bolts"}
    )

    service._get_active_inquiry = AsyncMock(return_value=inquiry)

    mock_row = ProductSpecification(
        category_key="fasteners",
        product_key="bolts",
        product_name="Bolts",
        required_fields=["diameter"],
        fields=[{"key": "diameter", "label": "Diameter", "question": "What size?"}]
    )
    session.execute.return_value = MagicMock(scalar_one_or_none=lambda: mock_row)

    message = {"body_text": "finish: zinc plated", "from_phone": "919999999999"}

    result = asyncio.run(service._edit_active_inquiry(session, user, conversation, message))

    assert inquiry.structured_json["finish"] == "zinc plated"
    assert conversation.current_state == InquiryStatus.ready_to_route.value
    assert "Finish: zinc plated" in result.response_interaction.body
