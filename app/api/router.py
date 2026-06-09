from fastapi import APIRouter

from app.api.routes import webhooks

api_router = APIRouter()

# WhatsApp webhook endpoints are the public API surface for the current backend.
api_router.include_router(webhooks.router, prefix="/webhooks", tags=["webhooks"])
