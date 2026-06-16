import json
from datetime import datetime, timedelta, UTC
from typing import Any

import structlog

from app.core.config import settings


logger = structlog.get_logger(__name__)


class CloudTasksService:
    # Schedules delayed workflow callbacks. Local mode returns a mock task payload.
    def __init__(self, project_id: str | None = None, location: str | None = None, enabled: bool | None = None) -> None:
        self.project_id = project_id or settings.gcp_project_id
        self.location = location or settings.cloud_tasks_location
        self.enabled = settings.use_cloud_tasks if enabled is None else enabled
        self._client = None

    def create_http_task(
        self,
        queue_id: str,
        url: str,
        payload: dict[str, Any],
        delay_minutes: int = 0,
        oidc_service_account: str | None = None,
    ) -> dict[str, Any]:
        run_at = datetime.now(UTC) + timedelta(minutes=delay_minutes)
        if not self.enabled or settings.app_env == "local":
            task = {
                "mock": True,
                "queue": queue_id,
                "url": url,
                "payload": payload,
                "schedule_time": run_at.isoformat(),
            }
            logger.info("cloud_tasks_local_fallback", queue=queue_id, url=url)
            return task

        if not self.project_id:
            raise RuntimeError("GCP_PROJECT_ID is required when Cloud Tasks is enabled.")

        try:
            from google.protobuf import timestamp_pb2

            client = self._tasks_client()
            parent = client.queue_path(self.project_id, self.location, queue_id)
            timestamp = timestamp_pb2.Timestamp()
            timestamp.FromDatetime(run_at)
            task = {
                "http_request": {
                    "http_method": "POST",
                    "url": url,
                    "headers": {"Content-Type": "application/json"},
                    "body": json.dumps(payload, default=str).encode("utf-8"),
                },
                "schedule_time": timestamp,
            }
            service_account = oidc_service_account or settings.cloud_tasks_oidc_service_account
            if service_account:
                task["http_request"]["oidc_token"] = {
                    "service_account_email": service_account,
                    "audience": settings.cloud_run_base_url,
                }
            response = client.create_task(request={"parent": parent, "task": task})
            logger.info("cloud_task_created", queue=queue_id, task_name=response.name)
            return {"name": response.name, "schedule_time": run_at.isoformat()}
        except Exception as exc:
            logger.exception("cloud_task_create_failed", queue=queue_id, error=str(exc))
            raise

    def schedule_supplier_followup(self, inquiry_id: str, supplier_id: str, delay_minutes: int = 10) -> dict[str, Any]:
        return self.create_http_task(
            settings.supplier_followup_queue,
            f"{settings.cloud_run_base_url}{settings.api_v1_prefix}/tasks/supplier-followup",
            {"inquiry_id": inquiry_id, "supplier_id": supplier_id},
            delay_minutes=delay_minutes,
        )

    def schedule_inquiry_expiry(self, inquiry_id: str, delay_minutes: int = 30) -> dict[str, Any]:
        return self.create_http_task(
            settings.inquiry_expiry_queue,
            f"{settings.cloud_run_base_url}{settings.api_v1_prefix}/tasks/inquiry-expiry",
            {"inquiry_id": inquiry_id},
            delay_minutes=delay_minutes,
        )

    def _tasks_client(self):
        if self._client is None:
            from google.cloud import tasks_v2

            self._client = tasks_v2.CloudTasksClient()
        return self._client
