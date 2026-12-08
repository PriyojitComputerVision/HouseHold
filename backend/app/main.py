"""FastAPI application: API + static frontend + background worker."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api.site_meta import router as site_meta_router
from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.errors import install_error_handlers
from app.core.logging_config import setup_logging
from app.database.session import SessionLocal, dispose_engine
from app.middleware.security import (
    CSRFMiddleware,
    HTTPSRedirectMiddleware,
    OriginCheckMiddleware,
    RateLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.workers.runner import Worker

log = logging.getLogger("app")


class FrontendFiles(StaticFiles):
    """Static front end that never serves source maps (CWE-540: they expose the unminified source)."""

    def lookup_path(self, path: str):
        if path.lower().endswith(".map"):
            return "", None
        return super().lookup_path(path)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging()
    settings.validate_for_production()
    settings.ensure_dirs()
    from app.services import bootstrap_service

    try:
        async with SessionLocal() as db:
            await bootstrap_service.run(db)
    except Exception:
        log.exception("Bootstrap failed - has the database been migrated? (uv run alembic upgrade head)")
        raise
    worker = None
    if settings.worker_enabled:
        worker = Worker()
        worker.start()
    yield
    if worker:
        await worker.stop()
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    # The interactive API docs and schema map every endpoint, so they are only served outside production.
    docs = not settings.is_production
    app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan,
                  docs_url="/api/docs" if docs else None, redoc_url="/api/redoc" if docs else None,
                  openapi_url="/api/openapi.json" if docs else None)
    install_error_handlers(app)
    # Order: last added runs first.
    app.add_middleware(CSRFMiddleware)
    app.add_middleware(RateLimitMiddleware)
    app.add_middleware(OriginCheckMiddleware)
    app.add_middleware(SecurityHeadersMiddleware)
    # CORS: same-origin only unless CORS_ORIGINS lists explicit trusted origins (never "*", validated in config).
    # Without this middleware browsers send no CORS headers back, so other sites cannot read API responses.
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True,
                           allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                           allow_headers=["Content-Type", "X-CSRF-Token"], max_age=600)
    if settings.force_https:
        app.add_middleware(HTTPSRedirectMiddleware)
    app.include_router(api_router)
    app.include_router(site_meta_router)

    @app.get("/health", include_in_schema=False)
    async def health():
        try:
            async with SessionLocal() as db:
                await db.execute(text("select 1"))
            return {"status": "ok", "database": "ok"}
        except Exception as exc:
            log.error("Health check: database unavailable: %s", exc)
            return JSONResponse(status_code=503, content={"status": "degraded", "database": "unavailable"})

    frontend = settings.frontend_dir
    if frontend.exists():
        @app.get("/", include_in_schema=False)
        async def root():
            return RedirectResponse("/index.html")

        app.mount("/", FrontendFiles(directory=frontend, html=True), name="frontend")
    else:
        log.warning("Frontend directory not found: %s", frontend)
    return app


app = create_app()
