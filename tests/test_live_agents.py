import pytest
import asyncio
from unittest.mock import AsyncMock, patch, MagicMock
from app.agentic.router_agent import MessageRouterAgent, RouterAgentInput, RouterAgentOutput, MessageIntent
from app.agentic.inquiry_extractor import InquiryExtractorAgent, InquiryExtractionInput, InquiryExtractionOutput
from app.agentic.quote_parser import SupplierQuoteParserAgent, SupplierQuoteParseInput, SupplierQuoteParseOutput, QuoteResponseType, QuoteAvailability
from app.agentic.quote_summarizer import BuyerQuoteSummarizerAgent, BuyerQuoteSummaryInput, BuyerQuoteSummaryOutput
from app.agentic.research_agent import HardwareResearchAgent, ResearchSpecificationOutput, SpecField
from app.services.workflow_orchestrator import WorkflowOrchestrator
from app.models.conversation import Conversation
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.user import User, Buyer


@pytest.mark.asyncio
async def test_live_router_agent() -> None:
    router = MessageRouterAgent()
    mock_output = RouterAgentOutput(intent=MessageIntent.help, confidence=0.9, reason="Mocked help")
    
    with patch("app.agentic.router_agent.is_live_agent_enabled", return_value=True), \
         patch("app.agentic.router_agent.run_adk_agent", new_callable=AsyncMock) as mock_run:
        mock_run.return_value = mock_output
        res = await router.classify(RouterAgentInput(message_text="Help"))
        assert res.intent == MessageIntent.help
        assert res.reason == "Mocked help"
        mock_run.assert_called_once()


@pytest.mark.asyncio
async def test_live_inquiry_extractor_and_research_agent() -> None:
    extractor = InquiryExtractorAgent()
    research = HardwareResearchAgent()
    
    mock_extract = InquiryExtractionOutput(
        product_category="tools",
        product_key="laser_level",
        product_name="Laser Level",
        structured_json={"quantity": 5},
        confidence=0.9,
        reason="Mocked extraction"
    )
    
    mock_research = ResearchSpecificationOutput(
        product_name="Laser Level",
        aliases=["laser level"],
        required_fields=["accuracy", "quantity"],
        optional_fields=["brand"],
        fields=[
            SpecField(key="accuracy", label="Accuracy", question="What accuracy do you need?"),
            SpecField(key="quantity", label="Quantity", question="How many?"),
            SpecField(key="brand", label="Brand", question="Any preferred brand?")
        ]
    )
    
    session = AsyncMock()
    # Mock database select for spec catalog search to miss, triggering research agent
    session.execute.return_value = MagicMock(scalar_one_or_none=lambda: None, scalars=lambda: MagicMock(all=lambda: []))
    
    with patch("app.agentic.inquiry_extractor.is_live_agent_enabled", return_value=True), \
         patch("app.agentic.inquiry_extractor.run_adk_agent", new_callable=AsyncMock) as mock_run_extract, \
         patch("app.agentic.research_agent.is_live_agent_enabled", return_value=True), \
         patch("app.agentic.research_agent.run_adk_agent", new_callable=AsyncMock) as mock_run_research:
         
        mock_run_extract.return_value = mock_extract
        mock_run_research.return_value = mock_research
        
        plan = await extractor.build_intake_plan(
            InquiryExtractionInput(raw_message="Need laser level qty 5"),
            session=session
        )
        
        assert plan.ready_to_route is False
        assert plan.missing_spec_plan is not None
        assert plan.missing_spec_plan.product_key == "laser_level"
        assert plan.missing_spec_plan.missing_fields == ["accuracy", "brand"]
        assert plan.missing_spec_plan.next_field == "accuracy"
        mock_run_extract.assert_called_once()
        mock_run_research.assert_called_once()


@pytest.mark.asyncio
async def test_live_quote_parser() -> None:
    parser = SupplierQuoteParserAgent()
    mock_output = SupplierQuoteParseOutput(
        response_type=QuoteResponseType.quote,
        price=120.0,
        currency="INR",
        availability=QuoteAvailability.in_stock,
        eta_text="2 days",
        confidence=0.95
    )
    
    with patch("app.agentic.quote_parser.is_live_agent_enabled", return_value=True), \
         patch("app.agentic.quote_parser.run_adk_agent", new_callable=AsyncMock) as mock_run:
        mock_run.return_value = mock_output
        res = await parser.parse(SupplierQuoteParseInput(inquiry_id="inq-1", supplier_id="sup-1", raw_reply="Rs 120 ready"))
        assert res.response_type == QuoteResponseType.quote
        assert res.price == 120.0
        mock_run.assert_called_once()


@pytest.mark.asyncio
async def test_live_quote_summarizer() -> None:
    summarizer = BuyerQuoteSummarizerAgent()
    mock_output = BuyerQuoteSummaryOutput(
        inquiry_id="inq-1",
        options=[],
        summary_text="Mocked summary text",
        needs_more_quotes=True
    )
    
    with patch("app.agentic.quote_summarizer.is_live_agent_enabled", return_value=True), \
         patch("app.agentic.quote_summarizer.run_adk_agent", new_callable=AsyncMock) as mock_run:
        mock_run.return_value = mock_output
        res = await summarizer.summarize(BuyerQuoteSummaryInput(inquiry_id="inq-1"))
        assert res.summary_text == "Mocked summary text"
        mock_run.assert_called_once()


@pytest.mark.asyncio
async def test_orchestrator_custom_feedback_loop() -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()
    
    user = User(phone="919999999999")
    user.language = "en"
    buyer = Buyer(id="buyer-1", user_id="user-1")
    
    # Conversation is in missing_specs, and has just completed all missing specs
    conversation = Conversation(
        user_id="user-1",
        current_state=InquiryStatus.missing_specs.value,
        metadata_json={"next_field": "diameter"}
    )
    
    inquiry = Inquiry(
        id="inq-123",
        status=InquiryStatus.missing_specs,
        structured_json={"quantity": 100},
        metadata_json={"product_key": "bolts", "product_name": "Bolts"}
    )
    
    orchestrator._ensure_buyer = AsyncMock(return_value=buyer)
    orchestrator._get_active_inquiry = AsyncMock(return_value=inquiry)
    
    # Mock first template for bolts
    from app.agentic.spec_templates import ProductTemplate, SpecField, MissingSpecPlan
    bolts_template = ProductTemplate(
        category_key="fasteners",
        product_key="bolts",
        label="Bolts",
        required_fields=["diameter"],
        fields=[SpecField(key="diameter", label="Diameter", question="What size?", options=[])]
    )
    
    mock_catalog = MagicMock()
    mock_catalog.identify.return_value = bolts_template
    mock_catalog.first_template.return_value = bolts_template
    mock_catalog.plan_missing_specs.return_value = MissingSpecPlan(
        product_key="bolts",
        missing_fields=[],
        ready=True
    )
    
    with patch("app.agentic.inquiry_extractor.is_live_agent_enabled", return_value=False), \
         patch.object(orchestrator.inquiry_extractor, "_get_catalog", return_value=mock_catalog):
         
        # Answer the last missing field "diameter"
        result = await orchestrator._handle_buyer_inquiry(
            session, user, conversation, {"body_text": "M10"}
        )
        
        # Result should ask for custom feedback spec
        assert conversation.current_state == InquiryStatus.missing_specs.value
        assert conversation.metadata_json["awaiting_feedback_spec"] is True
        assert "other custom specification" in result.response_interaction.body
        
        # Next message supplies custom spec "finish: black oxide"
        result2 = await orchestrator._handle_buyer_inquiry(
            session, user, conversation, {"body_text": "finish: black oxide"}
        )
        
        # Now it should proceed to confirmation
        assert conversation.current_state == InquiryStatus.ready_to_route.value
        assert inquiry.structured_json["finish"] == "black oxide"
        assert inquiry.metadata_json["feedback_specs"]["finish"] == "black oxide"


@pytest.mark.asyncio
async def test_orchestrator_skips_feedback_spec_inbound() -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()
    
    user = User(phone="919999999999")
    user.language = "en"
    buyer = Buyer(id="buyer-1", user_id="user-1")
    
    conversation = Conversation(
        user_id="user-1",
        current_state=InquiryStatus.missing_specs.value,
        metadata_json={"next_field": "diameter", "awaiting_feedback_spec": True}
    )
    
    inquiry = Inquiry(
        id="inq-123",
        status=InquiryStatus.missing_specs,
        structured_json={"quantity": 100, "diameter": "M10"},
        metadata_json={"product_key": "bolts", "product_name": "Bolts"}
    )
    
    orchestrator._get_or_create_user = AsyncMock(return_value=user)
    orchestrator._get_or_create_conversation = AsyncMock(return_value=conversation)
    orchestrator._ensure_buyer = AsyncMock(return_value=buyer)
    orchestrator._get_active_inquiry = AsyncMock(return_value=inquiry)
    
    # Send "Skip" message
    message = {
        "from": "919999999999",
        "body_text": "feedback_skip",
        "interactive_id": "feedback_skip",
        "interactive_title": "Skip",
    }
    
    # This should bypass the router and transition the state directly
    result = await orchestrator.handle_inbound_message(session, message)
    
    assert conversation.current_state == InquiryStatus.ready_to_route.value
    assert conversation.metadata_json == {}
    assert inquiry.status == InquiryStatus.ready_to_route


@pytest.mark.asyncio
async def test_manual_route_matching_on_reply() -> None:
    from app.models.user import Supplier
    from app.models.supplier_delivery import InquirySupplierRoute, InquirySupplierRouteStatus

    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()

    supplier = Supplier(id="sup-100", user_id="user-100")
    inquiry = Inquiry(
        id="inq-100",
        status=InquiryStatus.routed_to_suppliers,
        metadata_json={"short_code": "YQ-100XYZ"}
    )
    # Simulate a manually routed inquiry that does NOT have short_code in the route metadata
    route = InquirySupplierRoute(
        inquiry_id="inq-100",
        supplier_id="sup-100",
        status=InquirySupplierRouteStatus.sent,
        metadata_json={}
    )

    # Mock DB execute result for routes query
    mock_execute_res = MagicMock()
    mock_execute_res.scalars.return_value.all.return_value = [route]
    session.execute.return_value = mock_execute_res

    # Mock session.get for Inquiry lookup
    session.get.return_value = inquiry

    # Call _find_supplier_route_for_reply with raw reply containing the short code
    found_route = await orchestrator._find_supplier_route_for_reply(
        session, supplier, "YQ-100XYZ We Have"
    )

    assert found_route is not None
    assert found_route.inquiry_id == "inq-100"
    assert found_route.supplier_id == "sup-100"
