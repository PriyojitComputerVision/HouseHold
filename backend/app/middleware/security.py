"""Security middleware: security headers, Origin check, CSRF double-submit check, rate limiting."""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque
from urllib.parse import urlsplit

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


# Pages that embed Google Sign-In's iframe, which does not send Cross-Origin-Embedder-Policy headers itself.
COEP_EXEMPT_PAGES = {"/login.html"}


def build_csp() -> str:
    s = get_settings()
    connect = ["'self'", "https://accounts.google.com/gsi/"]
    if s.neon_auth_url:
        parts = urlsplit(s.neon_auth_url)
        connect.append(f"{parts.scheme}://{parts.netloc}")
    return ("default-src 'self'; script-src 'self' https://accounts.google.com/gsi/client; "
            "style-src 'self' https://accounts.google.com/gsi/style; "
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
        # Popups (Google Sign-In) keep a link back to us; other windows are isolated from this one.
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
        # Our files may only be loaded by our own pages (blocks cross-site <script>/<img> inclusion and
        # Spectre-style leaks of API responses).
        h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        # Cross-origin subresources (e.g. Google profile pictures) load without cookies.
        if request.url.path not in COEP_EXEMPT_PAGES:
            h.setdefault("Cross-Origin-Embedder-Policy", "credentialless")
        if get_settings().secure_cookies:
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.url.path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")
            h.setdefault("X-Robots-Tag", "noindex, nofollow")
        else:
            # Front-end files: the browser must check with the server before reusing its copy (a cheap 304
            # when unchanged), so after a deploy every page gets matching new scripts. Without this,
            # browsers guess a lifetime and can mix a new page script with an old cached module.
            h.setdefault("Cache-Control", "no-cache")
        return response


def _origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


class OriginCheckMiddleware(BaseHTTPMiddleware):
    """Reject state-changing API calls sent from another site (defence in depth next to CORS and CSRF).

    Browsers always send Origin on cross-origin POST/PUT/PATCH/DELETE, so a request whose Origin is not
    this site, PUBLIC_BASE_URL or one of CORS_ORIGINS came from a page we do not trust. Requests without
    an Origin header (curl, server-to-server, older same-origin navigations) are left to the CSRF check.
    """

    async def dispatch(self, request: Request, call_next):
        origin = request.headers.get("origin")
        if origin is not None and request.method in UNSAFE and request.url.path.startswith("/api/"):
            if not self._allowed(request, origin):
                log.warning("Cross-origin %s %s blocked (origin %r) from %s", request.method, request.url.path,
                            origin[:100], request.client.host if request.client else "?")
                return _error(403, "ORIGIN_DENIED", "This request came from another website and was blocked.")
        return await call_next(request)

    @staticmethod
    def _allowed(request: Request, origin: str) -> bool:
        if origin == "null":
            return False
        origin = origin.lower().rstrip("/")
        s = get_settings()
        trusted = set(s.cors_origins)
        if s.public_base_url:
            trusted.add(s.public_base_url.lower())
        if origin in trusted:
            return True
        # Same site: compare host[:port] with what the client asked for (a browser on another site cannot set
        # Host or X-Forwarded-Host). The scheme is not compared because a TLS proxy may hide it.
        netloc = urlsplit(origin).netloc
        hosts = {request.headers.get("host", "").lower()}
        fwd = request.headers.get("x-forwarded-host")
        if fwd:
            hosts.add(fwd.split(",")[0].strip().lower())
        return bool(netloc) and netloc in hosts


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
