from fastapi import APIRouter

from app.api.routes import admin, inquiries, suppliers, webhooks

api_router = APIRouter()

# Versioned route groups keep webhook, supplier, inquiry, and admin surfaces separate.
api_router.include_router(webhooks.router, prefix="/webhooks", tags=["webhooks"])
api_router.include_router(inquiries.router, prefix="/inquiries", tags=["inquiries"])
api_router.include_router(suppliers.router, prefix="/suppliers", tags=["suppliers"])
api_router.include_router(admin.router, prefix="/admin", tags=["admin"])
