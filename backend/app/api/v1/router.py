from fastapi import APIRouter

from app.api.v1 import auth, birthdays, expenses, family, finance, investments, notices, platform, users

api_router = APIRouter(prefix="/api/v1")
for r in (
    auth.router, auth.sessions_router, users.router, users.households_router, expenses.router,
    expenses.receipts_router, expenses.categories_router, finance.budgets_router, finance.recurring_router,
    finance.analytics_router, platform.sheets_router, platform.ml_router, platform.reports_router,
    platform.audit_router, platform.notifications_router, platform.config_router, investments.router,
    notices.router, birthdays.router, family.router,
):
    api_router.include_router(r)

# Endpoints that are intentionally public (everything else must use guard()).
PUBLIC_ENDPOINTS = {
    ("POST", "/api/v1/auth/register"), ("POST", "/api/v1/auth/login"), ("POST", "/api/v1/auth/google"),
    ("POST", "/api/v1/auth/neon"), ("POST", "/api/v1/auth/refresh"), ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/forgot-password"), ("POST", "/api/v1/auth/reset-password"),
    ("GET", "/api/v1/config/public"),
}
