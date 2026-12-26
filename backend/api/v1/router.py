from fastapi import APIRouter
from api.v1.endpoints import insights, management
from api.v1.endpoints import delivery, verify, bulk, dashboard, admin, notifications, config

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(insights.router)
api_router.include_router(management.router)
api_router.include_router(verify.router)
api_router.include_router(bulk.router)
api_router.include_router(delivery.router)
api_router.include_router(dashboard.router)
api_router.include_router(admin.router)
api_router.include_router(notifications.router)
api_router.include_router(config.router)
