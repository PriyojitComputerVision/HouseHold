"""Security middleware: security headers, CSRF double-submit check, rate limiting."""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core.config import get_settings
from app.core.security import constant_time_equals

log = logging.getLogger("app.security")

UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
# Endpoints used before a session exists (protected by SameSite cookies + rate limits).
CSRF_EXEMPT = {"/api/v1/auth/login", "/api/v1/auth/register", "/api/v1/auth/google", "/api/v1/auth/neon",
               "/api/v1/auth/forgot-password", "/api/v1/auth/reset-password"}
RATE_LIMITED_PREFIXES = ("/api/v1/auth/login", "/api/v1/auth/register", "/api/v1/auth/google", "/api/v1/auth/neon",
                         "/api/v1/auth/forgot-password", "/api/v1/auth/reset-password", "/api/v1/auth/refresh")


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message, "details": None}})


def build_csp() -> str:
    from urllib.parse import urlsplit

    s = get_settings()
    connect = ["'self'", "https://accounts.google.com/gsi/"]
    if s.neon_auth_url:
        parts = urlsplit(s.neon_auth_url)
        connect.append(f"{parts.scheme}://{parts.netloc}")
    return ("default-src 'self'; script-src 'self' https://accounts.google.com/gsi/client; "
            "style-src 'self' 'unsafe-inline' https://accounts.google.com/gsi/style; "
            "img-src 'self' data: blob: https://*.googleusercontent.com; "
            f"frame-src https://accounts.google.com/gsi/; connect-src {' '.join(connect)}; "
            "font-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    def __init__(self, app):
        super().__init__(app)
        self.CSP = build_csp()

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        h = response.headers
        h.setdefault("Content-Security-Policy", self.CSP)
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
        if get_settings().secure_cookies:
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
        return response


class CSRFMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if request.method in UNSAFE and path.startswith("/api/") and path not in CSRF_EXEMPT:
            uses_cookies = "hc_access" in request.cookies or "hc_refresh" in request.cookies
            bearer = request.headers.get("authorization", "").lower().startswith("bearer ")
            if uses_cookies and not bearer:
                cookie = request.cookies.get("hc_csrf", "")
                header = request.headers.get("x-csrf-token", "")
                if not cookie or not header or not constant_time_equals(cookie, header):
                    log.warning("CSRF check failed for %s %s from %s", request.method, path,
                                request.client.host if request.client else "?")
                    return _error(403, "CSRF_FAILED", "Security check failed. Please reload the page and try again.")
        return await call_next(request)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Sliding-window limit per client IP for authentication endpoints (in-memory)."""

    def __init__(self, app):
        super().__init__(app)
        self.hits: dict[tuple[str, str], deque] = defaultdict(deque)

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if request.method == "POST" and path.startswith(RATE_LIMITED_PREFIXES):
            limit = get_settings().auth_rate_limit_per_minute
            ip = request.client.host if request.client else "?"
            key = (ip, path)
            now = time.monotonic()
            q = self.hits[key]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= limit:
                log.warning("Rate limit exceeded for %s on %s", ip, path)
                return _error(429, "TOO_MANY_REQUESTS", "Too many attempts. Please wait a minute and try again.")
            q.append(now)
            if len(self.hits) > 10000:
                self.hits.clear()
        return await call_next(request)


class HTTPSRedirectMiddleware(BaseHTTPMiddleware):
    """Redirect plain HTTP to HTTPS when FORCE_HTTPS=true (honours X-Forwarded-Proto from a trusted proxy)."""

    async def dispatch(self, request: Request, call_next):
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        if proto == "http" and request.url.path != "/health":
            from starlette.responses import RedirectResponse

            return RedirectResponse(str(request.url.replace(scheme="https")), status_code=308)
        return await call_next(request)
