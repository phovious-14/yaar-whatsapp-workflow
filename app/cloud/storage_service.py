from pathlib import Path
import re
from urllib.parse import urlparse

import structlog

from app.core.config import settings


logger = structlog.get_logger(__name__)


class CloudStorageService:
    # Stores future WhatsApp images, PDFs, BOMs, and product photos.
    def __init__(self, bucket_name: str | None = None) -> None:
        self.bucket_name = bucket_name or settings.cloud_storage_bucket
        self._client = None

    def upload_bytes(self, object_name: str, data: bytes, content_type: str = "application/octet-stream") -> str | None:
        if settings.app_env == "local" or not self.bucket_name:
            path = Path("public/uploads") / object_name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            uri = path.resolve().as_uri()
            logger.info("storage_local_fallback", object_name=object_name, uri=uri)
            return uri
        try:
            bucket = self._storage_client().bucket(self.bucket_name)
            blob = bucket.blob(object_name)
            blob.upload_from_string(data, content_type=content_type)
            uri = f"gs://{self.bucket_name}/{object_name}"
            logger.info("storage_upload_ok", uri=uri)
            return uri
        except Exception as exc:
            logger.exception("storage_upload_failed", object_name=object_name, error=str(exc))
            raise

    def upload_file(self, object_name: str, file_path: str | Path, content_type: str = "application/octet-stream") -> str | None:
        path = Path(file_path)
        return self.upload_bytes(object_name, path.read_bytes(), content_type=content_type)

    def download_bytes(self, object_uri: str) -> bytes:
        parsed = urlparse(object_uri)
        if parsed.scheme == "file":
            path = parsed.path[1:] if re.match(r"^/[A-Za-z]:", parsed.path) else parsed.path
            return Path(path).read_bytes()
        if parsed.scheme != "gs" or not parsed.netloc:
            raise ValueError("Unsupported storage URI")
        object_name = parsed.path.lstrip("/")
        return self._storage_client().bucket(parsed.netloc).blob(object_name).download_as_bytes()

    def delete(self, object_uri: str) -> None:
        parsed = urlparse(object_uri)
        if parsed.scheme == "file":
            raw_path = parsed.path[1:] if re.match(r"^/[A-Za-z]:", parsed.path) else parsed.path
            path = Path(raw_path)
            path.unlink(missing_ok=True)
            return
        if parsed.scheme != "gs" or not parsed.netloc:
            raise ValueError("Unsupported storage URI")
        self._storage_client().bucket(parsed.netloc).blob(parsed.path.lstrip("/")).delete()

    def _storage_client(self):
        if self._client is None:
            from google.cloud import storage

            self._client = storage.Client(project=settings.gcp_project_id or None)
        return self._client
