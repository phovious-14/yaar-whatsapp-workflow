from fastapi import FastAPI

from app.api.router import api_router
from app.core.config import settings
from app.core.logging import configure_logging


def run_migrations() -> None:
    import os
    if os.getenv("APP_ENV") == "production":
        import alembic.config
        import alembic.command
        import structlog

        logger = structlog.get_logger(__name__)
        logger.info("production_env_detected_running_migrations")
        try:
            alembic_cfg = alembic.config.Config("alembic.ini")
            alembic.command.upgrade(alembic_cfg, "head")
            logger.info("migrations_completed_successfully")
        except Exception as e:
            logger.exception("migrations_failed", error=str(e))


def create_app() -> FastAPI:
    # Configure JSON logs before routes start handling webhook traffic.
    configure_logging()

    # Run database migrations on startup in production
    run_migrations()

    # Keep the app factory small so tests and workers can import it safely.
    app = FastAPI(title=settings.app_name, version="0.1.0")
    app.include_router(api_router, prefix=settings.api_v1_prefix)



    # Mount admin panel pages and api routes at root level
    from app.api.routes.admin import router as admin_router
    app.include_router(admin_router)



    @app.get("/healthz", tags=["system"])
    async def healthz() -> dict[str, str]:
        # Lightweight health check for Docker/local tunnel verification.
        return {"status": "ok", "service": settings.app_name}

    return app


app = create_app()
