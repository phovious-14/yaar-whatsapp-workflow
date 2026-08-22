from fastapi import APIRouter

from app.api.routes import webhooks, pubsub_handlers, cloud_tasks_handlers, payu, mobile, mobile_auth, internal

api_router = APIRouter()

# WhatsApp webhook endpoints are the public API surface for the current backend.
api_router.include_router(webhooks.router, prefix="/webhooks", tags=["webhooks"])
api_router.include_router(pubsub_handlers.router, prefix="/pubsub", tags=["pubsub"])
api_router.include_router(cloud_tasks_handlers.router, prefix="/tasks", tags=["tasks"])
api_router.include_router(payu.router, prefix="/payu", tags=["payu"])
api_router.include_router(mobile.router, prefix="/mobile", tags=["mobile"])
api_router.include_router(mobile_auth.router, prefix="/mobile/auth", tags=["mobile-auth"])
api_router.include_router(internal.router, prefix="/internal", tags=["internal"])
