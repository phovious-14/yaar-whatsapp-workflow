import asyncio
from unittest.mock import AsyncMock, patch, MagicMock
import pytest

from app.cloud.vertex_ai_service import GeminiService
from app.services.workflow_orchestrator import WorkflowOrchestrator, WorkflowResult
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.user import User, Supplier, UserRole
from app.agentic.supplier_matcher import SupplierCandidate


def test_gemini_service_embedding() -> None:
    service = GeminiService()
    vector = service.get_embedding("M8 hex bolt")
    assert isinstance(vector, list)
    assert len(vector) == 768
    assert all(isinstance(val, float) for val in vector)


def test_gemini_service_transcribe_audio() -> None:
    service = GeminiService()
    transcription = service.transcribe_audio(b"fake audio data", "audio/ogg")
    assert transcription == "Mock voice transcription: Need M10 stainless steel bolts"


def test_process_audio_transcription() -> None:
    orchestrator = WorkflowOrchestrator()
    transcription = asyncio.run(orchestrator._process_audio_transcription("mock-media-id", "audio/ogg"))
    assert transcription == "Mock voice transcription: Need M10 stainless steel bolts"


def test_process_image_ocr() -> None:
    orchestrator = WorkflowOrchestrator()
    ocr_text = asyncio.run(orchestrator._process_image_ocr("mock-media-id"))
    assert ocr_text == "Mock OCR text: M10 stainless steel bolt 100 pieces"


def test_handle_inbound_message_with_image_ocr() -> None:
    orchestrator = WorkflowOrchestrator()
    
    session = AsyncMock()
    user = User(id="user-123", phone="919999999999", role=UserRole.buyer, language="en", is_active=True)
    conversation = MagicMock()
    conversation.current_state = "registered"
    conversation.metadata_json = {}
    
    orchestrator._get_or_create_user = AsyncMock(return_value=user)
    orchestrator._get_or_create_conversation = AsyncMock(return_value=conversation)
    orchestrator._privacy_consent_required = MagicMock(return_value=False)
    
    # Mock routing classification so it classifies as a new inquiry
    mock_router_result = MagicMock()
    mock_router_result.intent.value = "new_inquiry"
    orchestrator.router.classify = AsyncMock(return_value=mock_router_result)
    
    # Mock registration/inquiry shell handler
    mock_register_result = WorkflowResult(handled=True, response_text="Success")
    orchestrator._register_buyer = AsyncMock(return_value=mock_register_result)
    
    message = {
        "provider_message_id": "msg-1",
        "from_phone": "919999999999",
        "message_type": "image",
        "media": {
            "id": "media-123",
            "type": "image",
            "caption": "Please quote this"
        }
    }
    
    result = asyncio.run(orchestrator.handle_inbound_message(session, message))
    assert result.handled is True
    
    # Verify that the message body_text has been updated with OCR text
    assert "Mock OCR text: M10" in message["body_text"]
    assert "Please quote this" in message["body_text"]


def test_handle_inbound_message_with_audio_transcription() -> None:
    orchestrator = WorkflowOrchestrator()
    
    session = AsyncMock()
    user = User(id="user-123", phone="919999999999", role=UserRole.buyer, language="en", is_active=True)
    conversation = MagicMock()
    conversation.current_state = "registered"
    conversation.metadata_json = {}
    
    orchestrator._get_or_create_user = AsyncMock(return_value=user)
    orchestrator._get_or_create_conversation = AsyncMock(return_value=conversation)
    orchestrator._privacy_consent_required = MagicMock(return_value=False)
    
    # Mock routing classification so it classifies as a new inquiry
    mock_router_result = MagicMock()
    mock_router_result.intent.value = "new_inquiry"
    orchestrator.router.classify = AsyncMock(return_value=mock_router_result)
    
    # Mock registration/inquiry shell handler
    mock_register_result = WorkflowResult(handled=True, response_text="Success")
    orchestrator._register_buyer = AsyncMock(return_value=mock_register_result)
    
    message = {
        "provider_message_id": "msg-1",
        "from_phone": "919999999999",
        "message_type": "voice",
        "media": {
            "id": "media-123",
            "type": "voice",
            "mime_type": "audio/ogg"
        }
    }
    
    result = asyncio.run(orchestrator.handle_inbound_message(session, message))
    assert result.handled is True
    
    # Verify that the message body_text has been updated with transcribed text
    assert "Mock voice transcription: Need M10 stainless steel bolts" in message["body_text"]


def test_load_supplier_candidates_semantic_lookup() -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()
    
    inquiry = Inquiry(
        id="inq-123",
        status=InquiryStatus.routed_to_suppliers,
        structured_json={"product": "screws"},
        metadata_json={"product_category": "fasteners", "product_key": "screws"}
    )
    
    mock_supplier = Supplier(
        id="sup-123",
        shop_name="Fasteners Shop",
        categories=["fasteners"],
        products=["screws"],
        materials=["steel"],
        is_active=True,
        response_score=0.0,
        quote_quality_score=0.0,
        conversion_score=0.0,
        metadata_json={"verification_status": "approved"}
    )
    mock_user = User(phone="919876543210")
    
    mock_execute_result = MagicMock()
    mock_execute_result.all.return_value = [(mock_supplier, mock_user)]
    session.execute.return_value = mock_execute_result
    
    # Bypass active route and radius checks
    orchestrator._active_supplier_route_count = AsyncMock(return_value=0)
    orchestrator._supplier_within_radius = AsyncMock(return_value=True)
    
    candidates = asyncio.run(orchestrator._load_supplier_candidates(session, inquiry))
    
    assert len(candidates) == 1
    assert candidates[0].supplier_id == "sup-123"
    assert candidates[0].shop_name == "Fasteners Shop"
    
    # Verify query included ordered distance filter
    called_stmt = session.execute.call_args_list[0].args[0]
    assert "suppliers" in str(called_stmt)
    assert "<=>" in str(called_stmt)
