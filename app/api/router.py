from fastapi import APIRouter

from app.api.routes import webhooks

api_router = APIRouter()

# The cleaned local demo only exposes WhatsApp webhook endpoints.
api_router.include_router(webhooks.router, prefix="/webhooks", tags=["webhooks"])
