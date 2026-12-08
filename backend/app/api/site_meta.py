"""Crawler and security metadata: robots.txt, sitemap.xml and security.txt (RFC 9116).

These are public, read-only and contain no household data. Only the sign-in and welcome pages are
offered to search engines; the app itself and the API are disallowed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from html import escape  # escapes & < > " ' for XML text too

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from app.core.config import get_settings

router = APIRouter(include_in_schema=False)

# Pages anyone may see before signing in (and that are worth listing in the sitemap).
PUBLIC_PAGES = ("/index.html", "/login.html", "/register.html")
# Static assets crawlers need to render those pages.
PUBLIC_ASSETS = ("/css/", "/js/", "/vendor/", "/favicon.svg")
CACHE = "public, max-age=3600"


def base_url(request: Request) -> str:
    """The site's public origin: PUBLIC_BASE_URL when set, otherwise the request's own origin."""
    configured = get_settings().public_base_url
    if configured:
        return configured
    return f"{request.url.scheme}://{request.url.netloc}"


@router.get("/robots.txt")
async def robots_txt(request: Request) -> PlainTextResponse:
    lines = ["User-agent: *", "Allow: /$"]
    lines += [f"Allow: {p}" for p in PUBLIC_PAGES + PUBLIC_ASSETS]
    lines += ["Allow: /.well-known/security.txt", "Disallow: /api/", "Disallow: /", "",
              f"Sitemap: {base_url(request)}/sitemap.xml", ""]
    return PlainTextResponse("\n".join(lines), headers={"Cache-Control": CACHE})


@router.get("/sitemap.xml")
async def sitemap_xml(request: Request) -> Response:
    base = base_url(request)
    frontend = get_settings().frontend_dir
    urls = []
    for page in PUBLIC_PAGES:
        path = frontend / page.lstrip("/")
        if not path.is_file():
            continue
        lastmod = datetime.fromtimestamp(path.stat().st_mtime, UTC).date().isoformat()
        priority = "1.0" if page == "/index.html" else "0.5"
        urls.append(f"  <url><loc>{escape(base + page)}</loc><lastmod>{lastmod}</lastmod>"
                    f"<changefreq>monthly</changefreq><priority>{priority}</priority></url>")
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + "\n".join(urls) + "\n</urlset>\n")
    return Response(body, media_type="application/xml", headers={"Cache-Control": CACHE})


@router.get("/.well-known/security.txt")
@router.get("/security.txt")
async def security_txt(request: Request) -> PlainTextResponse:
    s = get_settings()
    # RFC 9116 requires an Expires date less than a year ahead; generating it keeps it always valid.
    expires = (datetime.now(UTC) + timedelta(days=180)).replace(microsecond=0)
    lines = [f"Contact: {s.security_contact}",
             f"Expires: {expires.isoformat().replace('+00:00', 'Z')}",
             "Preferred-Languages: en",
             f"Canonical: {base_url(request)}/.well-known/security.txt",
             f"Policy: {s.security_policy_url}", ""]
    return PlainTextResponse("\n".join(lines), headers={"Cache-Control": CACHE})
