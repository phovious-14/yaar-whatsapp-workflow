from dataclasses import dataclass, field

import httpx
import structlog
from fastapi.concurrency import run_in_threadpool
from google.auth.transport.requests import Request
from google.oauth2.id_token import fetch_id_token

from app.core.config import settings


logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class ProductionTesterDirectory:
    items: list[dict] = field(default_factory=list)
    available: bool = True


async def load_production_testers() -> ProductionTesterDirectory:
    if settings.app_env != "staging":
        return ProductionTesterDirectory()

    base_url = settings.production_backend_url.rstrip("/")
    if not base_url:
        return ProductionTesterDirectory(available=False)

    try:
        token = await run_in_threadpool(fetch_id_token, Request(), base_url)
        async with httpx.AsyncClient(timeout=5) as client:
            response = await client.get(
                f"{base_url}/api/v1/internal/whatsapp-testers",
                headers={"Authorization": f"Bearer {token}"},
            )
        response.raise_for_status()
        items = response.json().get("items", [])
        if not isinstance(items, list):
            raise ValueError("Invalid tester directory response")
        return ProductionTesterDirectory(items=items)
    except Exception as exc:
        logger.warning("production_tester_directory_unavailable", error=str(exc))
        return ProductionTesterDirectory(available=False)
