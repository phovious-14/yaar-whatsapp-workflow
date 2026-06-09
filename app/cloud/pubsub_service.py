import json
from collections.abc import Callable
from typing import Any

import structlog

from app.core.config import settings


logger = structlog.get_logger(__name__)


class PubSubService:
    # Lazy Pub/Sub wrapper. Local mode can call a fallback handler directly.
    def __init__(self, project_id: str | None = None, enabled: bool | None = None) -> None:
        self.project_id = project_id or settings.gcp_project_id
        self.enabled = settings.use_pubsub if enabled is None else enabled
        self._publisher = None

    def publish_json(
        self,
        topic_id: str,
        payload: dict[str, Any],
        local_handler: Callable[[dict[str, Any]], Any] | None = None,
        ordering_key: str | None = None,
    ) -> str | None:
        if not self.enabled or settings.app_env == "local":
            logger.info("pubsub_local_fallback", topic=topic_id)
            if local_handler:
                local_handler(payload)
            return None

        if not self.project_id:
            raise RuntimeError("GCP_PROJECT_ID is required when Pub/Sub is enabled.")

        try:
            publisher = self._publisher_client()
            topic_path = publisher.topic_path(self.project_id, topic_id)
            data = json.dumps(payload, default=str).encode("utf-8")
            future = publisher.publish(topic_path, data=data, ordering_key=ordering_key or "")
            message_id = future.result(timeout=15)
            logger.info("pubsub_publish_ok", topic=topic_id, message_id=message_id)
            return message_id
        except Exception as exc:
            logger.exception("pubsub_publish_failed", topic=topic_id, error=str(exc))
            raise

    def publish_whatsapp_inbound(self, payload: dict[str, Any], local_handler: Callable[[dict[str, Any]], Any] | None = None) -> str | None:
        return self.publish_json(settings.pubsub_whatsapp_inbound_topic, payload, local_handler=local_handler)

    def publish_agent_workflow(self, payload: dict[str, Any], local_handler: Callable[[dict[str, Any]], Any] | None = None) -> str | None:
        return self.publish_json(settings.pubsub_agent_workflow_topic, payload, local_handler=local_handler)

    def publish_supplier_reply(self, payload: dict[str, Any], local_handler: Callable[[dict[str, Any]], Any] | None = None) -> str | None:
        return self.publish_json(settings.pubsub_supplier_reply_topic, payload, local_handler=local_handler)

    def _publisher_client(self):
        if self._publisher is None:
            from google.cloud import pubsub_v1

            self._publisher = pubsub_v1.PublisherClient()
        return self._publisher
