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
        # The audience must match the base URL of our Cloud Run service.
        audience = settings.cloud_run_base_url
        claim = id_token.verify_oauth2_token(
            token,
            requests.Request(),
            audience=audience
        )
        # Verify token issuer is Google
        if claim.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}:
            raise ValueError("Wrong issuer")
            
        logger.info("gcp_oidc_token_verified", email=claim.get("email"))
    except Exception as e:
        logger.warning("gcp_oidc_verification_failed", error=str(e))
        raise HTTPException(status_code=403, detail="Invalid GCP OIDC Token")
