import structlog

from app.core.config import settings


logger = structlog.get_logger(__name__)


class SecretManagerService:
    # Reads secrets at runtime when a value cannot be injected as an env var.
    def __init__(self, project_id: str | None = None) -> None:
        self.project_id = project_id or settings.gcp_project_id
        self._client = None

    def access_secret(self, secret_id: str, version: str = "latest", default: str | None = None) -> str | None:
        if settings.app_env == "local":
            logger.info("secret_manager_local_fallback", secret_id=secret_id)
            return default
        if not self.project_id:
            raise RuntimeError("GCP_PROJECT_ID is required to access Secret Manager.")

        try:
            name = f"projects/{self.project_id}/secrets/{secret_id}/versions/{version}"
            response = self._secret_client().access_secret_version(request={"name": name})
            return response.payload.data.decode("utf-8")
        except Exception as exc:
            logger.exception("secret_manager_access_failed", secret_id=secret_id, error=str(exc))
            if default is not None:
                return default
            raise

    def _secret_client(self):
        if self._client is None:
            from google.cloud import secretmanager

            self._client = secretmanager.SecretManagerServiceClient()
        return self._client
