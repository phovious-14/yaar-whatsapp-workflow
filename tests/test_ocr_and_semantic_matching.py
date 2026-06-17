import pytest
from unittest.mock import AsyncMock, patch, MagicMock
from app.agentic.supplier_matcher import SupplierMatcher, SupplierMatchInput, SupplierCandidate
from app.services.workflow_orchestrator import WorkflowOrchestrator
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.user import User, Supplier


def test_supplier_matcher_semantic_boost() -> None:
    matcher = SupplierMatcher()
    
    # 768-dimensional mock vectors
    query_emb = [0.1] * 768
    # Supplier 1 has exact matching embedding (cosine similarity = 1.0)
    emb_match = [0.1] * 768
    # Supplier 2 has orthogonal/non-matching embedding
    emb_nomatch = [-0.1] * 768
    
    sup1 = SupplierCandidate(
        supplier_id="sup-1",
        shop_name="Match Shop",
        categories=["screws"],
        products=["screws"],
        embedding=emb_match,
        is_active=True
    )
    sup2 = SupplierCandidate(
        supplier_id="sup-2",
        shop_name="Other Shop",
        categories=["screws"],
        products=["screws"],
        embedding=emb_nomatch,
        is_active=True
    )
    
    req = SupplierMatchInput(
        product_category="screws",
        product_key="screws",
        query_embedding=query_emb,
        limit=2
    )
    
    res = matcher.find_matches(req, [sup1, sup2])
    
    assert len(res.matches) >= 1
    # sup-1 should score much higher than sup-2 due to semantic boost
    match_ids = [m.supplier_id for m in res.matches]
    assert "sup-1" in match_ids
    
    sup1_match = next(m for m in res.matches if m.supplier_id == "sup-1")
    sup2_match = next((m for m in res.matches if m.supplier_id == "sup-2"), None)
    
    assert "strong semantic catalog match" in sup1_match.reasons
    if sup2_match:
        assert sup1_match.score > sup2_match.score


@pytest.mark.asyncio
@patch("app.services.whatsapp_client.WhatsAppClient.download_media")
@patch("app.services.workflow_orchestrator.WorkflowOrchestrator._perform_ocr")
async def test_workflow_orchestrator_ocr_extraction(mock_perform_ocr, mock_download) -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()
    
    # Mock media download
    mock_download.return_value = (b"fake_image_bytes", "image/png", "test.png")
    # Mock OCR extraction text
    mock_perform_ocr.return_value = "M10 Screws 50 pieces"
    
    # Mock user and conversation lookup
    mock_user = User(id="user-123", phone_e164="919999999999", role="buyer", preferred_language="en")
    mock_conv = MagicMock()
    mock_conv.current_state = "buyer_onboarding_done"
    mock_conv.metadata_json = {}
    
    orchestrator._get_or_create_user = AsyncMock(return_value=mock_user)
    orchestrator._get_or_create_conversation = AsyncMock(return_value=mock_conv)
    orchestrator.router.classify = AsyncMock()
    
    message = {
        "from_phone": "919999999999",
        "message_type": "image",
        "media": {
            "type": "image",
            "id": "media-12345",
            "caption": "Please source this ASAP"
        }
    }
    
    # Call the orchestrator
    with patch("app.services.workflow_orchestrator.logger") as mock_logger:
        await orchestrator.handle_inbound_message(session, message)
        
        # Verify message body text was updated with extracted OCR text and caption
        assert "M10 Screws 50 pieces" in message["body_text"]
        assert "Please source this ASAP" in message["body_text"]
        
        # Verify OCR success was logged
        mock_logger.info.assert_any_call(
            "ocr_extraction_success",
            media_id="media-12345",
            text="M10 Screws 50 pieces\nPlease source this ASAP"
        )
