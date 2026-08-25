import asyncio
from unittest.mock import AsyncMock, patch, MagicMock
import pytest

from app.cloud.vertex_ai_service import GeminiService
from app.services.workflow_orchestrator import WorkflowOrchestrator, WorkflowResult
from app.models.inquiry import Inquiry, InquiryStatus
from app.models.user import Buyer, User, Supplier, UserRole
from app.services.supplier_candidate_search import NearbySupplierRow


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


def test_load_supplier_candidates_uses_spatial_prefilter(monkeypatch) -> None:
    orchestrator = WorkflowOrchestrator()
    session = AsyncMock()
    
    inquiry = Inquiry(
        id="inq-123",
        buyer_id="buyer-123",
        raw_message="Need machine screws",
        status=InquiryStatus.routed_to_suppliers,
        structured_json={"product": "screws"},
        metadata_json={
            "product_category": "fasteners",
            "product_key": "screws",
            "catalog_product_id": "machine-screws",
            "gps": {"latitude": 23.0225, "longitude": 72.5714},
        },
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
    mock_user = User(id="supplier-user", phone="919876543210")
    buyer = Buyer(id="buyer-123", user_id="buyer-user")

    spatial_loader = AsyncMock(
        return_value=[
            NearbySupplierRow(
                supplier=mock_supplier,
                user=mock_user,
                distance_km=2.4,
                service_radius_km=25.0,
                active_route_count=0,
            )
        ]
    )
    monkeypatch.setattr(
        "app.services.workflow_orchestrator.load_nearby_supplier_rows",
        spatial_loader,
    )
    monkeypatch.setattr(
        "app.services.workflow_orchestrator.matching_offerings_for_suppliers",
        AsyncMock(return_value={"sup-123": []}),
    )
    session.get.return_value = buyer
    
    candidates = asyncio.run(orchestrator._load_supplier_candidates(session, inquiry))
    
    assert len(candidates) == 1
    assert candidates[0].supplier_id == "sup-123"
    assert candidates[0].shop_name == "Fasteners Shop"
    assert candidates[0].distance_km == 2.4
    spatial_loader.assert_awaited_once_with(
        session,
        buyer_latitude=23.0225,
        buyer_longitude=72.5714,
        catalog_product_id="machine-screws",
        product_key="screws",
        buyer_user_id="buyer-user",
    )
