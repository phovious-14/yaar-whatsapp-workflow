from fastapi import FastAPI

from app.api.router import api_router
from app.core.config import settings
from app.core.logging import configure_logging


def create_app() -> FastAPI:
    # Configure JSON logs before routes start handling webhook traffic.
    configure_logging()

    # Keep the app factory small so tests and workers can import it safely.
    app = FastAPI(title=settings.app_name, version="0.1.0")
    app.include_router(api_router, prefix=settings.api_v1_prefix)

    @app.get("/healthz", tags=["system"])
    async def healthz() -> dict[str, str]:
        # Lightweight health check for Docker/local tunnel verification.
        return {"status": "ok", "service": settings.app_name}

    return app


app = create_app()
