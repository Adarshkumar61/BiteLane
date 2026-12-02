from fastapi import APIRouter

from app.api.admin_restaurant_applications import router as admin_restaurant_applications_router
from app.api.auth import router as auth_router
from app.api.health import router as health_router
from app.api.restaurant_applications import router as restaurant_applications_router

api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(restaurant_applications_router)
api_router.include_router(admin_restaurant_applications_router)
api_router.include_router(health_router)
