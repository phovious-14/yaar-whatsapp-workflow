from fastapi import Header, HTTPException, Request
from google.oauth2 import id_token
from google.auth.transport import requests
import structlog
from app.core.config import settings

logger = structlog.get_logger(__name__)

async def verify_gcp_oidc_token(
    request: Request,
    authorization: str | None = Header(None)
) -> None:
    """FastAPI dependency to verify GCP OIDC id_tokens.
    
    Used to secure Google Cloud Pub/Sub push callbacks and Google Cloud Tasks callbacks.
    """
    if settings.app_env == "local":
        return

    if not authorization or not authorization.startswith("Bearer "):
        logger.warning("gcp_oidc_missing_authorization_header")
        raise HTTPException(status_code=401, detail="Missing authorization token")
        
    token = authorization.split(" ")[1]
    try:
        # Verify token claims using Google's certificate endpoints.
        # First verify the token signature without audience check, then manually validate audience.
        claim = id_token.verify_oauth2_token(
            token,
            requests.Request(),
            audience=None
        )
        # Verify token issuer and bind callbacks to our explicit runtime identity.
        if claim.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}:
            raise ValueError("Wrong issuer")
            
        aud = claim.get("aud")
        base_url = settings.cloud_run_base_url
        if not aud or not (aud == base_url or aud.startswith(base_url + "/")):
            raise ValueError(f"Audience mismatch: expected {base_url}, got {aud}")

        allowed_accounts = {
            value.strip().lower()
            for value in (
                settings.gcp_oidc_allowed_service_accounts
                or settings.cloud_tasks_oidc_service_account
            ).split(",")
            if value.strip()
        }
        email = str(claim.get("email") or "").lower()
        if not claim.get("email_verified") or email not in allowed_accounts:
            raise ValueError("Service account identity is not allowed")

        logger.info("gcp_oidc_token_verified", email=claim.get("email"))
    except Exception as e:
        logger.warning("gcp_oidc_verification_failed", error=str(e))
        raise HTTPException(status_code=403, detail="Invalid GCP OIDC Token")
