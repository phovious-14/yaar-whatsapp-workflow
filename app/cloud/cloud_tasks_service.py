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
        task_id: str | None = None,
    ) -> dict[str, Any]:
        run_at = datetime.now(UTC) + timedelta(minutes=delay_minutes)
        if not self.enabled or settings.app_env == "local":
            task = {
                "mock": True,
                "queue": queue_id,
                "url": url,
                "payload": payload,
                "schedule_time": run_at.isoformat(),
                "task_id": task_id,
            }
            logger.info("cloud_tasks_local_fallback", queue=queue_id, url=url)
            return task

        if not self.project_id:
            raise RuntimeError("GCP_PROJECT_ID is required when Cloud Tasks is enabled.")

        try:
            from google.api_core.exceptions import AlreadyExists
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
            if task_id:
                task["name"] = client.task_path(
                    self.project_id,
                    self.location,
                    queue_id,
                    task_id,
                )
            service_account = oidc_service_account or settings.cloud_tasks_oidc_service_account
            if service_account:
                task["http_request"]["oidc_token"] = {
                    "service_account_email": service_account,
                    "audience": settings.cloud_run_base_url,
                }
            try:
                response = client.create_task(request={"parent": parent, "task": task})
            except AlreadyExists:
                logger.info("cloud_task_already_exists", queue=queue_id, task_id=task_id)
                return {
                    "name": task["name"],
                    "schedule_time": run_at.isoformat(),
                    "already_exists": True,
                }
            logger.info("cloud_task_created", queue=queue_id, task_name=response.name)
            return {"name": response.name, "schedule_time": run_at.isoformat()}
        except Exception as exc:
            logger.exception("cloud_task_create_failed", queue=queue_id, error=str(exc))
            raise

    def schedule_supplier_followup(
        self,
        inquiry_id: str,
        supplier_id: str,
        delay_minutes: int = 10,
        retry_number: int = 0,
        generation: str = "initial",
    ) -> dict[str, Any]:
        return self.create_http_task(
            settings.supplier_followup_queue,
            f"{settings.cloud_run_base_url}{settings.api_v1_prefix}/tasks/supplier-followup",
            {
                "inquiry_id": inquiry_id,
                "supplier_id": supplier_id,
                "retry_number": retry_number,
                "generation": generation,
            },
            delay_minutes=delay_minutes,
            task_id=(
                f"supplier-followup-{inquiry_id}-{supplier_id}-"
                f"{generation}-{retry_number}"
            ),
        )

    def schedule_inquiry_expiry(self, inquiry_id: str, delay_minutes: int = 30) -> dict[str, Any]:
        return self.create_http_task(
            settings.inquiry_expiry_queue,
            f"{settings.cloud_run_base_url}{settings.api_v1_prefix}/tasks/inquiry-expiry",
            {"inquiry_id": inquiry_id},
            delay_minutes=delay_minutes,
            task_id=f"inquiry-expiry-{inquiry_id}",
        )

    def schedule_whatsapp_window_reminder(
        self,
        phone: str,
        provider_message_id: str,
        delay_minutes: int | None = None,
    ) -> dict[str, Any]:
        safe_message_id = "".join(ch for ch in provider_message_id if ch.isalnum() or ch in "-_")[-120:]
        return self.create_http_task(
            settings.whatsapp_window_queue,
            f"{settings.cloud_run_base_url}{settings.api_v1_prefix}/tasks/whatsapp-window-reminder",
            {"phone": phone, "provider_message_id": provider_message_id},
            delay_minutes=(
                settings.whatsapp_window_reminder_minutes
                if delay_minutes is None
                else max(delay_minutes, 0)
            ),
            task_id=f"whatsapp-window-{safe_message_id}",
        )

    def schedule_mobile_push_receipt(
        self,
        receipt_id: str,
        user_id: str,
        delay_minutes: int = 15,
    ) -> dict[str, Any]:
        return self.create_http_task(
            settings.mobile_push_receipt_queue,
            f"{settings.cloud_run_base_url}{settings.api_v1_prefix}/tasks/mobile-push-receipt",
            {"receipt_id": receipt_id, "user_id": user_id},
            delay_minutes=delay_minutes,
            task_id=f"mobile-push-receipt-{receipt_id}",
        )

    def schedule_mobile_push_delivery(
        self,
        payload: dict[str, Any],
        *,
        delay_minutes: int,
        task_id: str,
    ) -> dict[str, Any]:
        return self.create_http_task(
            settings.mobile_push_queue,
            f"{settings.cloud_run_base_url}{settings.api_v1_prefix}/tasks/mobile-push-delivery",
            payload,
            delay_minutes=delay_minutes,
            task_id=f"mobile-push-{task_id}",
        )

    def schedule_email_recipient(
        self,
        recipient_id: str,
        delay_minutes: int = 0,
    ) -> dict[str, Any]:
        return self.create_http_task(
            settings.email_campaign_queue,
            f"{settings.cloud_run_base_url}{settings.api_v1_prefix}/tasks/email-recipient",
            {"recipient_id": recipient_id},
            delay_minutes=delay_minutes,
            task_id=f"email-recipient-{recipient_id}",
        )

    def _tasks_client(self):
        if self._client is None:
            from google.cloud import tasks_v2

            self._client = tasks_v2.CloudTasksClient()
        return self._client
