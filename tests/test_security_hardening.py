import hmac
import json
import time
from hashlib import sha256
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from app.api.routes.admin import check_admin_auth, sign_data
from app.api.routes.pubsub_handlers import router as pubsub_router
from app.api.routes.webhooks import router as webhooks_router
from app.core.config import settings


def test_webhook_signature_verification() -> None:
    app = FastAPI()
    app.include_router(webhooks_router)
    client = TestClient(app)
    body = b'{"object": "whatsapp_business_account", "entry": []}'
    secret = "my-test-secret"
    signature = "sha256=" + hmac.new(secret.encode(), body, sha256).hexdigest()

    with patch.object(settings, "whatsapp_app_secret", secret):
        assert client.post("/whatsapp", content=body).status_code == 403
        response = client.post(
            "/whatsapp",
            content=body,
            headers={"X-Hub-Signature-256": "sha256=invalid"},
        )
        assert response.status_code == 403

        with (
            patch("app.api.routes.webhooks.parse_whatsapp_messages", return_value=[]),
            patch("app.api.routes.webhooks.parse_status_updates", return_value=[]),
        ):
            response = client.post(
                "/whatsapp",
                content=body,
                headers={"X-Hub-Signature-256": signature},
            )
        assert response.status_code == 200
        assert response.json() == {"status": "accepted"}


@patch("app.core.gcp_auth.id_token.verify_oauth2_token")
def test_gcp_oidc_validation(mock_verify) -> None:
    app = FastAPI()
    app.include_router(pubsub_router)
    client = TestClient(app)

    with (
        patch.object(settings, "app_env", "production"),
        patch.object(settings, "cloud_run_base_url", "https://my-service-url"),
        patch.object(
            settings,
            "gcp_oidc_allowed_service_accounts",
            "pubsub@project.iam.gserviceaccount.com",
        ),
    ):
        response = client.post(
            "/inbound-message",
            json={"message": {"data": "eyJncmVldGluZyI6ICJoZWxsbyJ9"}},
        )
        assert response.status_code == 401

        mock_verify.side_effect = Exception("Token expired")
        response = client.post(
            "/inbound-message",
            json={"message": {"data": "eyJncmVldGluZyI6ICJoZWxsbyJ9"}},
            headers={"Authorization": "Bearer invalid-token"},
        )
        assert response.status_code == 403

        mock_verify.side_effect = None
        mock_verify.return_value = {
            "iss": "https://accounts.google.com",
            "email": "pubsub@project.iam.gserviceaccount.com",
            "email_verified": True,
            "aud": "https://my-service-url",
        }
        with (
            patch(
                "app.api.routes.pubsub_handlers._decode_pubsub_envelope",
                return_value={"provider_message_id": "test_id"},
            ),
            patch(
                "app.api.routes.pubsub_handlers._message_already_processed",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.api.routes.pubsub_handlers.deliver_pending_outbox",
                new=AsyncMock(),
            ),
        ):
            response = client.post(
                "/inbound-message",
                json={"message": {"data": "eyJncmVldGluZyI6ICJoZWxsbyJ9"}},
                headers={"Authorization": "Bearer valid-token"},
            )
        assert response.status_code == 200
        assert response.json() == {"status": "duplicate"}


def test_admin_session_cookie_expiration() -> None:
    secret = "admin-test-secret"
    request = MagicMock(spec=Request)
    request.method = "GET"

    with patch.object(settings, "secret_key", secret):
        expired = json.dumps(
            {"admin_authenticated": True, "exp": time.time() - 3600}
        )
        request.cookies = {"admin_session": sign_data(expired, secret)}
        with pytest.raises(HTTPException) as exc_info:
            check_admin_auth(request)
        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Session expired"

        active = json.dumps(
            {"admin_authenticated": True, "exp": time.time() + 3600}
        )
        request.cookies = {"admin_session": sign_data(active, secret)}
        assert check_admin_auth(request) is True

        legacy = json.dumps({"admin_authenticated": True})
        request.cookies = {"admin_session": sign_data(legacy, secret)}
        with pytest.raises(HTTPException) as exc_info:
            check_admin_auth(request)
        assert exc_info.value.status_code == 401
        assert exc_info.value.detail == "Session expired"
