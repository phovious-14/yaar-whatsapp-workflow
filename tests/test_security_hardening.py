import hmac
import json
import time
from hashlib import sha256
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import verify_meta_signature
from app.api.routes.webhooks import router as webhooks_router
from app.api.routes.pubsub_handlers import router as pubsub_router
from app.api.routes.cloud_tasks_handlers import router as tasks_router
from app.api.routes.admin import check_admin_auth, sign_data


# 1. Test Webhook Signature verification
def test_webhook_signature_verification() -> None:
    app = FastAPI()
    app.include_router(webhooks_router)
    client = TestClient(app)

    body = b'{"object": "whatsapp_business_account", "entry": []}'
    secret = "my-test-secret"
    expected_sig = "sha256=" + hmac.new(secret.encode(), body, sha256).hexdigest()

    # When secret is configured
    with patch.object(settings, "whatsapp_app_secret", secret), patch.object(settings, "app_env", "production"):
        # Missing header -> 403
        res = client.post("/whatsapp", content=body)
        assert res.status_code == 403
        assert res.json() == {"detail": "Invalid signature"}

        # Invalid signature -> 403
        res = client.post("/whatsapp", content=body, headers={"X-Hub-Signature-256": "sha256=invalid"})
        assert res.status_code == 403

        # Valid signature -> 200/accepted (mocks will prevent further DB work, but signature passes)
        with patch("app.api.routes.webhooks.parse_whatsapp_messages", return_value=[]), \
             patch("app.api.routes.webhooks.parse_status_updates", return_value=[]), \
             patch("app.api.routes.webhooks._update_message_status") as mock_update:
            res = client.post("/whatsapp", content=body, headers={"X-Hub-Signature-256": expected_sig})
            assert res.status_code == 200
            assert res.json() == {"status": "accepted"}


# 2. Test GCP OIDC Token Validation
@patch("app.core.gcp_auth.id_token.verify_oauth2_token")
def test_gcp_oidc_validation(mock_verify) -> None:
    app = FastAPI()
    app.include_router(pubsub_router)
    client = TestClient(app)

    with patch.object(settings, "app_env", "production"), \
         patch.object(settings, "cloud_run_base_url", "https://my-service-url"):
        
        # Missing auth header -> 401
        res = client.post("/inbound-message", json={"message": {"data": "eyJncmVldGluZyI6ICJoZWxsbyJ9"}})
        assert res.status_code == 401

        # Invalid OIDC token -> 403
        mock_verify.side_effect = Exception("Token expired")
        res = client.post(
            "/inbound-message",
            json={"message": {"data": "eyJncmVldGluZyI6ICJoZWxsbyJ9"}},
            headers={"Authorization": "Bearer invalid-token"}
        )
        assert res.status_code == 403

        # Valid OIDC token -> Proceed to handler (which might return Status or trigger logic)
        mock_verify.side_effect = None
        mock_verify.return_value = {"iss": "https://accounts.google.com", "email": "pubsub@project.iam.gserviceaccount.com"}
        
        with patch("app.api.routes.pubsub_handlers._decode_pubsub_envelope", return_value={"provider_message_id": "test_id"}), \
             patch("app.api.routes.pubsub_handlers._message_already_processed", return_value=True):
            res = client.post(
                "/inbound-message",
                json={"message": {"data": "eyJncmVldGluZyI6ICJoZWxsbyJ9"}},
                headers={"Authorization": "Bearer valid-token"}
            )
            # The token passes authentication and returns duplicate (which means it got past security)
            assert res.status_code == 200
            assert res.json() == {"status": "duplicate"}


# 3. Test Admin Session Cookie Expiration
def test_admin_session_cookie_expiration() -> None:
    secret = "admin-test-secret"
    
    with patch.object(settings, "secret_key", secret):
        # Test Expired cookie
        expired_payload = json.dumps({"admin_authenticated": True, "exp": time.time() - 3600})
        expired_cookie = sign_data(expired_payload, secret)

        # Create a mock request
        request = MagicMock(spec=Request)
        request.cookies = {"admin_session": expired_cookie}

        with pytest.raises(HTTPException) as exc_info:
            check_admin_auth(request)
        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Session expired"

        # Test Active cookie
        active_payload = json.dumps({"admin_authenticated": True, "exp": time.time() + 3600})
        active_cookie = sign_data(active_payload, secret)
        request.cookies = {"admin_session": active_cookie}

        assert check_admin_auth(request) is True

        # Test Missing exp claim
        legacy_payload = json.dumps({"admin_authenticated": True})
        legacy_cookie = sign_data(legacy_payload, secret)
        request.cookies = {"admin_session": legacy_cookie}

        with pytest.raises(HTTPException) as exc_info:
            check_admin_auth(request)
        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Session expired"
