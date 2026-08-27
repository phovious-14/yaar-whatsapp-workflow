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


async def verify_staging_runtime_oidc_token(
    request: Request,
    authorization: str | None = Header(None),
) -> None:
    """Allow only the configured staging runtime to call production internals."""
    if settings.app_env == "local":
        return
    if settings.app_env != "production":
        raise HTTPException(status_code=404, detail="Directory is available from production only")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing authorization token")

    try:
        claim = id_token.verify_oauth2_token(
            authorization.split(" ", 1)[1],
            requests.Request(),
            audience=None,
        )
        audience = claim.get("aud")
        expected_audience = settings.cloud_run_base_url.rstrip("/")
        email = str(claim.get("email") or "").lower()
        if claim.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}:
            raise ValueError("Wrong issuer")
        if not audience or not (
            audience == expected_audience or audience.startswith(expected_audience + "/")
        ):
            raise ValueError("Audience mismatch")
        if (
            not claim.get("email_verified")
            or email != settings.staging_runtime_service_account.strip().lower()
        ):
            raise ValueError("Only the staging runtime may access this directory")
    except Exception as exc:
        logger.warning("staging_directory_oidc_verification_failed", error=str(exc))
        raise HTTPException(status_code=403, detail="Invalid staging directory token") from exc


# Compatibility name for the existing tester-directory endpoint.
verify_staging_directory_oidc_token = verify_staging_runtime_oidc_token


async def verify_production_promotion_oidc_token(
    request: Request,
    authorization: str | None = Header(None),
) -> None:
    """Allow the production runtime to read and retire staging supplier profiles."""
    if settings.app_env == "local":
        return
    if settings.app_env != "staging":
        raise HTTPException(status_code=404, detail="Promotion snapshots are available from staging only")
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing authorization token")

    allowed_accounts = {
        value.strip().lower()
        for value in (
            settings.production_runtime_service_account
            or settings.gcp_oidc_allowed_service_accounts
        ).split(",")
        if value.strip()
    }
    if not allowed_accounts:
        raise HTTPException(
            status_code=503,
            detail="Production promotion identity is not configured",
        )

    try:
        claim = id_token.verify_oauth2_token(
            authorization.split(" ", 1)[1],
            requests.Request(),
            audience=None,
        )
        audience = claim.get("aud")
        expected_audience = settings.cloud_run_base_url.rstrip("/")
        email = str(claim.get("email") or "").lower()
        if claim.get("iss") not in {"accounts.google.com", "https://accounts.google.com"}:
            raise ValueError("Wrong issuer")
        if not audience or not (
            audience == expected_audience or audience.startswith(expected_audience + "/")
        ):
            raise ValueError("Audience mismatch")
        if not claim.get("email_verified") or email not in allowed_accounts:
            raise ValueError("Only the production runtime may access promotion snapshots")
    except Exception as exc:
        logger.warning("production_promotion_oidc_verification_failed", error=str(exc))
        raise HTTPException(status_code=403, detail="Invalid production promotion token") from exc
