import asyncio

from app.agentic.actions import AgentAction, InquiryState, allowed_action_names, is_action_allowed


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


def test_runtime_inquiry_cannot_adjust_published_specification() -> None:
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

    assert mock_row.required_fields == ["diameter"]
    assert len(mock_row.fields) == 1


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
    from app.models.product_spec import ProductSpecificationVersion

    added_rows = [call.args[0] for call in session.add.call_args_list]
    added_row = next(row for row in added_rows if isinstance(row, ProductSpecification))
    version = next(row for row in added_rows if isinstance(row, ProductSpecificationVersion))
    assert added_row.product_key == "anchors"
    assert added_row.status == "draft"
    assert version.status == "draft"


def test_ready_to_route_text_does_not_add_free_form_spec() -> None:
    from unittest.mock import AsyncMock
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    from app.models.user import Buyer, User
    from app.models.conversation import Conversation
    from app.models.inquiry import Inquiry, InquiryStatus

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

    message = {"body_text": "finish: black oxide", "from_phone": "919999999999"}

    result = asyncio.run(service._handle_buyer_inquiry(session, user, conversation, message))

    assert "finish" not in inquiry.structured_json
    assert result.handled is True
    assert "choose Edit Requirement" in result.response_interaction.body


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
        metadata_json={
            "product_key": "bolts",
            "spec_schema_snapshot": {
                "category_key": "fasteners",
                "product_key": "bolts",
                "label": "Bolts",
                "required_fields": ["diameter"],
                "fields": [{"key": "diameter", "label": "Diameter", "question": "What size?"}],
            },
        }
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
    assert "*Yaar review needed*" in result.response_text
    assert "before any supplier receives it" in result.response_text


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
    assert "choose Edit Requirement" in result.response_interaction.body


def test_orchestrator_edit_inquiry_replaces_full_requirement() -> None:
    from unittest.mock import AsyncMock
    from app.agentic.inquiry_extractor import InquiryExtractionOutput, InquiryIntakePlan
    from app.services.workflow_orchestrator import WorkflowOrchestrator
    from app.models.user import User
    from app.models.conversation import Conversation
    from app.models.inquiry import Inquiry, InquiryStatus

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

    service.inquiry_extractor.build_intake_plan = AsyncMock(
        return_value=InquiryIntakePlan(
            extraction=InquiryExtractionOutput(
                product_category="fasteners",
                product_key="bolts",
                product_name="Bolts",
                structured_json={
                    "diameter": "M10",
                    "length": "40mm",
                    "material": "SS304",
                    "quantity": 250,
                },
                confidence=0.98,
                reason="Complete corrected requirement",
            ),
            ready_to_route=True,
        )
    )

    message = {
        "body_text": "Need M10 x 40 SS304 bolts, 250 pieces",
        "from_phone": "919999999999",
    }

    result = asyncio.run(service._edit_active_inquiry(session, user, conversation, message))

    assert inquiry.raw_message == "Need M10 x 40 SS304 bolts, 250 pieces"
    assert inquiry.structured_json["diameter"] == "M10"
    assert inquiry.structured_json["quantity"] == 250
    assert "finish" not in inquiry.structured_json
    assert conversation.current_state == InquiryStatus.ready_to_route.value
    assert "*Diameter:* M10" in result.response_interaction.body
