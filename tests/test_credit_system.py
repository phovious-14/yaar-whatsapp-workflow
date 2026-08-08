import asyncio
from unittest.mock import AsyncMock, patch, MagicMock
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.services.workflow_orchestrator import WorkflowOrchestrator, WorkflowResult
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.quote import Quote
from app.models.user import Buyer, User, Supplier, UserRole
from app.models.credit import (
    SupplierCreditTransaction,
    SupplierPaymentTransaction,
    PaymentStatus,
    CreditTransactionType
)


@pytest.fixture
def payu_app() -> FastAPI:
    from app.api.routes.payu import router as payu_router
    app = FastAPI()
    app.include_router(payu_router, prefix="/api/v1/payu")
    return app


@pytest.fixture
def client(payu_app) -> TestClient:
    return TestClient(payu_app)


def test_credit_cost_calculation() -> None:
    orchestrator = WorkflowOrchestrator()
    # Cost calculation:
    # order value <= 5000: 1 credit
    # 5000 < value <= 20000: 2 credits
    # value > 20000: 4 credits
    assert orchestrator.calculate_credit_cost(1000) == 1
    assert orchestrator.calculate_credit_cost(5000) == 1
    assert orchestrator.calculate_credit_cost(5001) == 2
    assert orchestrator.calculate_credit_cost(20000) == 2
    assert orchestrator.calculate_credit_cost(20001) == 4
    assert orchestrator.calculate_credit_cost(100000) == 4


def test_calculate_quote_order_value() -> None:
    orchestrator = WorkflowOrchestrator()
    # If quantity in structured_json is missing, defaults to 1
    assert orchestrator.calculate_quote_order_value(150.0, {}) == 150.0
    # If quantity is valid
    assert orchestrator.calculate_quote_order_value(150.0, {"quantity": 10}) == 1500.0
    # If quantity is string
    assert orchestrator.calculate_quote_order_value(50.0, {"quantity": "100"}) == 5000.0


def test_show_credit_options() -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(id="user-123", phone="919999999999", role=UserRole.supplier, language="en")
    conversation = MagicMock()
    conversation.current_state = "registered"

    mock_supplier = Supplier(id="sup-123", user_id="user-123", credit_balance=10)

    mock_execute_res = MagicMock()
    mock_execute_res.scalar_one_or_none.return_value = mock_supplier
    session.execute.return_value = mock_execute_res

    result = asyncio.run(orchestrator._show_credit_options(session, user, conversation))
    assert result.handled is True
    assert result.response_interaction is not None
    assert "Current balance: 10 credits" in result.response_interaction.body
    assert "quote draft you started will remain saved" in result.response_interaction.body
    assert len(result.response_interaction.buttons) == 3


def test_process_credit_purchase_selection() -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(id="user-123", phone="919999999999", role=UserRole.supplier, language="en")
    conversation = MagicMock()
    conversation.current_state = "registered"

    mock_supplier = Supplier(id="sup-123", user_id="user-123", credit_balance=10)

    mock_execute_res = MagicMock()
    mock_execute_res.scalar_one_or_none.return_value = mock_supplier
    session.execute.return_value = mock_execute_res

    result = asyncio.run(orchestrator._process_credit_purchase_selection(session, user, conversation, "buy_pack_100"))
    assert result.handled is True
    assert "100 credits" in result.response_text
    assert "Rs 900" in result.response_text
    assert "/payu/checkout" in result.response_text

    session.add.assert_called_once()
    added_txn = session.add.call_args[0][0]
    assert isinstance(added_txn, SupplierPaymentTransaction)
    assert added_txn.supplier_id == "sup-123"
    assert added_txn.credits == 100
    assert added_txn.amount == 900.0


def test_quote_submission_blocked_by_insufficient_credits() -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(id="user-123", phone="919999999999", role=UserRole.supplier, language="en")
    conversation = MagicMock()
    conversation.current_state = "quoting_price_YQ-12345"
    conversation.metadata_json = {
        "quoting_code": "YQ-12345",
        "quoting_action": "ready",
        "price_basis": "unit",
    }

    mock_supplier = Supplier(id="sup-123", user_id="user-123", credit_balance=1)

    orchestrator._ensure_supplier = AsyncMock(return_value=mock_supplier)

    mock_route = MagicMock()
    mock_route.inquiry_id = "inq-123"
    orchestrator._find_supplier_route_for_reply = AsyncMock(return_value=mock_route)

    mock_inquiry = Inquiry(
        id="inq-123",
        status=InquiryStatus.waiting_for_quotes,
        structured_json={"quantity": 500},
    )
    session.get.return_value = mock_inquiry

    from app.agentic.quote_parser import (
        QuoteAvailability,
        QuoteResponseType,
        SupplierQuoteParseOutput,
    )
    mock_parser_out = SupplierQuoteParseOutput(
        response_type=QuoteResponseType.quote,
        price=50.0,
        currency="INR",
        unit="piece",
        availability=QuoteAvailability.in_stock,
        eta_text="today",
        minimum_order_qty=50,
        confidence=0.95,
    )
    orchestrator.quote_parser.parse = AsyncMock(return_value=mock_parser_out)
    orchestrator.is_credit_system_enabled = AsyncMock(return_value=True)

    message = {"body_text": "50"}
    result = asyncio.run(orchestrator._handle_supplier_quote_input(session, user, conversation, message))

    assert result.handled is True
    assert result.response_interaction is not None
    assert "Credit cost on buyer acceptance: 4 (balance: 1)" in result.response_interaction.body
    assert result.response_interaction.rows[0].id == "buy_credits"
    assert result.response_interaction.rows[1].id.startswith("quote_edit_")
    assert result.response_interaction.rows[2].id.startswith("quote_cancel_")


def test_quote_confirmation_deducts_credits() -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()

    user = User(id="buyer-123", phone="918888888888", role=UserRole.buyer, language="en")

    mock_quote = Quote(id="quote-123", inquiry_id="inq-123", supplier_id="sup-123", price=1000.0, structured_json={})
    mock_inquiry = Inquiry(
        id="inq-123",
        buyer_id="buyer-profile-123",
        status=InquiryStatus.quotes_ready,
        structured_json={"quantity": 1},
    )
    mock_supplier = Supplier(id="sup-123", user_id="user-sup", credit_balance=5)
    mock_supplier_user = User(id="user-sup", phone="919999999999", role=UserRole.supplier)

    session.get.side_effect = lambda model, obj_id, **kwargs: {
        Quote: mock_quote,
        Inquiry: mock_inquiry,
        Supplier: mock_supplier,
        User: mock_supplier_user
    }.get(model)
    buyer_result = MagicMock()
    buyer_result.scalar_one_or_none.return_value = Buyer(id="buyer-profile-123", user_id=user.id)
    session.execute.return_value = buyer_result
    orchestrator.is_credit_system_enabled = AsyncMock(return_value=True)

    result = asyncio.run(orchestrator._confirm_quote_selection(session, user, "confirm_quote_quote-123"))

    assert result.handled is True
    assert mock_supplier.credit_balance == 4
    assert mock_quote.structured_json["credits_deducted"] is True
    assert mock_inquiry.metadata_json["credit_cost"] == 1

    session.add.assert_called_once()
    added_txn = session.add.call_args[0][0]
    assert isinstance(added_txn, SupplierCreditTransaction)
    assert added_txn.amount == -1
    assert added_txn.balance_after == 4
    assert added_txn.transaction_type == CreditTransactionType.deduction


@patch("app.api.routes.payu.deliver_pending_outbox", new_callable=AsyncMock)
def test_payu_checkout_and_callback(mock_deliver, client) -> None:
    from app.core.database import get_session

    mock_db = AsyncMock()
    client.app.dependency_overrides[get_session] = lambda: mock_db

    # 1. Test GET /checkout
    mock_txn = SupplierPaymentTransaction(
        id="txn-123",
        supplier_id="sup-123",
        txnid="TXN_MOCK123",
        amount=500.0,
        credits=50,
        status=PaymentStatus.pending
    )
    mock_execute_res = MagicMock()
    mock_execute_res.scalar_one_or_none.return_value = mock_txn
    mock_db.execute.return_value = mock_execute_res

    mock_supplier = Supplier(id="sup-123", user_id="user-sup", credit_balance=5)
    mock_supplier_user = User(id="user-sup", phone="919999999999", name="Test Supplier")

    async def mock_get(model, obj_id):
        if model == Supplier:
            return mock_supplier
        if model == User:
            return mock_supplier_user
        return None
    mock_db.get.side_effect = mock_get

    response = client.get("/api/v1/payu/checkout?txnid=TXN_MOCK123")
    assert response.status_code == 200
    assert "PayU Billing Sandbox" in response.text
    assert "TXN_MOCK123" in response.text

    # 2. Test POST /callback (success)
    response_cb = client.post("/api/v1/payu/callback", data={
        "status": "success",
        "txnid": "TXN_MOCK123",
        "amount": "500.00",
        "productinfo": "50 Credits Package",
        "firstname": "Test Supplier",
        "email": "supplier@yaar.ai",
        "hash": "mock-hash",
        "key": "mock-key"
    })

    assert response_cb.status_code == 200
    assert "Payment Successful!" in response_cb.text
    assert mock_supplier.credit_balance == 55
    assert mock_txn.status == PaymentStatus.success

    # Verify transaction added to DB
    assert mock_db.add.call_count == 2
    added_txn = mock_db.add.call_args_list[0][0][0]
    assert isinstance(added_txn, SupplierCreditTransaction)
    assert added_txn.amount == 50
    assert added_txn.balance_after == 55
    assert added_txn.transaction_type == CreditTransactionType.purchase

    mock_deliver.assert_awaited_once_with(mock_db, "payu:TXN_MOCK123")


def test_credit_system_disabled_bypasses_check() -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()
    user = User(id="user-123", phone="919999999999", role=UserRole.supplier, language="en")
    conversation = MagicMock()
    conversation.metadata_json = {"quoting_code": "YQ-12345", "quoting_action": "ready"}

    mock_supplier = Supplier(id="sup-123", user_id="user-123", credit_balance=1)

    orchestrator._ensure_supplier = AsyncMock(return_value=mock_supplier)

    mock_route = MagicMock()
    mock_route.inquiry_id = "inq-123"
    orchestrator._find_supplier_route_for_reply = AsyncMock(return_value=mock_route)

    mock_inquiry = Inquiry(id="inq-123", structured_json={"quantity": 500}, metadata_json={})
    session.get.return_value = mock_inquiry

    from app.agentic.quote_parser import QuoteResponseType
    mock_parser_out = MagicMock()
    mock_parser_out.response_type = QuoteResponseType.quote
    mock_parser_out.price = 50.0
    mock_parser_out.currency = "INR"
    orchestrator.quote_parser.parse = AsyncMock(return_value=mock_parser_out)

    # Mock is_credit_system_enabled to return False
    orchestrator.is_credit_system_enabled = AsyncMock(return_value=False)

    # Mock quote summarizer to avoid LLM calls
    mock_summary_out = MagicMock()
    mock_summary_out.cheapest_option_number = None
    mock_summary_out.summary_text = "Mock summary"
    orchestrator.quote_summarizer.summarize = AsyncMock(return_value=mock_summary_out)

    # Mock session.execute to return empty list of quotes
    mock_execute_res = MagicMock()
    mock_execute_res.all.return_value = []
    session.execute.return_value = mock_execute_res

    message = {"body_text": "50"}
    result = asyncio.run(orchestrator._handle_supplier_quote_input(session, user, conversation, message))

    # Should not block with Insufficient Credits, should process quote submission
    assert result.handled is True
    assert "Insufficient Credits" not in (result.response_text or "")


def test_credit_system_disabled_bypasses_deduction() -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()

    user = User(id="buyer-123", phone="918888888888", role=UserRole.buyer, language="en")

    mock_quote = Quote(id="quote-123", inquiry_id="inq-123", supplier_id="sup-123", price=1000.0, structured_json={})
    mock_inquiry = Inquiry(
        id="inq-123",
        buyer_id="buyer-profile-123",
        status=InquiryStatus.quotes_ready,
        structured_json={"quantity": 1},
    )
    mock_supplier = Supplier(id="sup-123", user_id="user-sup", credit_balance=5)
    mock_supplier_user = User(id="user-sup", phone="919999999999", role=UserRole.supplier)

    session.get.side_effect = lambda model, obj_id, **kwargs: {
        Quote: mock_quote,
        Inquiry: mock_inquiry,
        Supplier: mock_supplier,
        User: mock_supplier_user
    }.get(model)

    # Mock is_credit_system_enabled to return False
    orchestrator.is_credit_system_enabled = AsyncMock(return_value=False)
    buyer_result = MagicMock()
    buyer_result.scalar_one_or_none.return_value = Buyer(id="buyer-profile-123", user_id=user.id)
    session.execute.return_value = buyer_result

    result = asyncio.run(orchestrator._confirm_quote_selection(session, user, "confirm_quote_quote-123"))

    assert result.handled is True
    # Balance should remain unchanged
    assert mock_supplier.credit_balance == 5
    # No credits_deducted key added
    assert "credits_deducted" not in (mock_quote.structured_json or {})
    # No transaction added to session
    session.add.assert_not_called()
