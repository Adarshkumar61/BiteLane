from fastapi import APIRouter

from app.api.admin import router as admin_router
from app.api.admin_payouts import router as admin_payouts_router
from app.api.admin_restaurant_applications import router as admin_restaurant_applications_router
from app.api.admin_vendor_invites import router as admin_vendor_invites_router
from app.api.auth import router as auth_router
from app.api.health import router as health_router
from app.api.internal_jobs import router as internal_jobs_router
from app.api.orders import router as orders_router
from app.api.payments import router as payments_router
from app.api.public_restaurants import router as public_restaurants_router
from app.api.push_subscriptions import router as push_subscriptions_router
from app.api.restaurant_applications import router as restaurant_applications_router
from app.api.restaurant_menu import router as restaurant_menu_router
from app.api.restaurant_orders import router as restaurant_orders_router
from app.api.restaurants import router as restaurants_router
from app.api.refunds import router as refunds_router
from app.api.vendor_payouts import router as vendor_payouts_router
from app.api.webhooks import router as webhooks_router

api_router = APIRouter()
api_router.include_router(auth_router)
api_router.include_router(public_restaurants_router)
api_router.include_router(orders_router)
api_router.include_router(payments_router)
api_router.include_router(restaurants_router)
api_router.include_router(restaurant_menu_router)
api_router.include_router(restaurant_orders_router)
api_router.include_router(restaurant_applications_router)
api_router.include_router(admin_restaurant_applications_router)
api_router.include_router(admin_vendor_invites_router)
api_router.include_router(admin_router)
api_router.include_router(admin_payouts_router)
api_router.include_router(vendor_payouts_router)
api_router.include_router(refunds_router)
api_router.include_router(webhooks_router)
api_router.include_router(push_subscriptions_router)
api_router.include_router(health_router)
api_router.include_router(internal_jobs_router)
