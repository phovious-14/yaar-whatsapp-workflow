from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.api.router import api_router
from app.contracts.admin_supplier_editor import admin_supplier_editor_contract
from app.core.config import settings
from app.core.database import engine
from app.core.logging import configure_logging


def run_migrations() -> None:
    if not settings.run_migrations_on_startup:
        return

    import alembic.command
    import alembic.config
    import structlog

    logger = structlog.get_logger(__name__)
    logger.warning("startup_migrations_enabled")
    alembic_cfg = alembic.config.Config("alembic.ini")
    alembic.command.upgrade(alembic_cfg, "head")
    logger.info("migrations_completed_successfully")


def create_app() -> FastAPI:
    configure_logging()
    run_migrations()

    managed = settings.app_env in {"staging", "production"}
    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        docs_url=None if managed else "/docs",
        redoc_url=None if managed else "/redoc",
        openapi_url=None if managed else "/openapi.json",
    )
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["*.run.app", "localhost", "127.0.0.1", "testserver"],
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Cache-Control"] = "no-store"
        return response

    app.include_router(api_router, prefix=settings.api_v1_prefix)

    from app.api.routes.admin import router as admin_router
    from app.api.routes.email_campaigns import router as email_campaigns_router

    app.include_router(admin_router)
    app.include_router(email_campaigns_router)

    @app.get("/", tags=["system"])
    async def root() -> dict[str, str]:
        return {
            "status": "ok",
            "service": settings.app_name,
            "environment": settings.app_env,
        }

    @app.get("/health", tags=["system"])
    @app.get("/healthz", tags=["system"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "service": settings.app_name}

    @app.get("/health/contracts/admin-supplier-editor", tags=["system"])
    async def admin_supplier_editor_health_contract() -> dict:
        return admin_supplier_editor_contract(settings.app_env)

    @app.get("/readyz", tags=["system"])
    async def readyz():
        try:
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        except Exception:
            return JSONResponse({"status": "not_ready"}, status_code=503)
        return {"status": "ready", "service": settings.app_name}

    return app


app = create_app()
