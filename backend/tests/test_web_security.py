"""IDOR across households, security headers (COEP/CORP), CORS/Origin checks, robots/sitemap/security.txt."""

from __future__ import annotations

from datetime import timedelta

import pytest

from app.core.timeutils import today


def _cat(api):
    return api.get("/api/v1/categories").json()[0]["id"]


def test_no_idor_across_households(client):
    """An Admin of another household guesses IDs: every record is hidden (404) or refused, never changed."""
    admin = client.super_admin()
    hh2 = admin.post("/api/v1/households", json={"name": "Neighbours"}).json()["id"]
    owner = client.make_user(admin, "victim")
    intruder = client.make_user(admin, "intruder", role="ADMIN", household_id=hh2)
    t = today()

    e = owner.post("/api/v1/expenses", json={"description": "Private", "amount": "500.00",
                                             "expense_date": t.isoformat(), "category_id": _cat(owner)}).json()
    inv = owner.post("/api/v1/investments", json={"name": "FD", "type": "FD", "start_date": t.isoformat(),
                                                  "interest_rate": "7", "opening_amount": "1000"}).json()
    budget = admin.put("/api/v1/budgets", json={"year": t.year, "month": t.month, "amount": "9000.00"}).json()
    rule = admin.post("/api/v1/recurring-expenses", json={
        "description": "Rent", "amount": "1000.00", "category_id": _cat(admin), "frequency": "MONTHLY",
        "start_date": (t - timedelta(days=5)).isoformat()}).json()
    victim_pk = next(u["id"] for u in admin.get("/api/v1/users").json() if u["user_id"] == "victim")

    attempts = [
        ("get", f"/api/v1/expenses/{e['id']}", None),
        ("patch", f"/api/v1/expenses/{e['id']}", {"amount": "1.00"}),
        ("delete", f"/api/v1/expenses/{e['id']}", None),
        ("post", f"/api/v1/expenses/{e['id']}/duplicate", {}),
        ("get", f"/api/v1/investments/{inv['id']}", None),
        ("patch", f"/api/v1/investments/{inv['id']}", {"name": "Mine now"}),
        ("delete", f"/api/v1/investments/{inv['id']}", None),
        ("delete", f"/api/v1/investments/{inv['id']}/transactions", None),
        ("delete", f"/api/v1/budgets/{budget['id']}", None),
        ("patch", f"/api/v1/recurring-expenses/{rule['id']}", {"amount": "1.00"}),
        ("delete", f"/api/v1/recurring-expenses/{rule['id']}", None),
        ("get", f"/api/v1/users/{victim_pk}", None),
        ("patch", f"/api/v1/users/{victim_pk}", {"full_name": "Hacked Name"}),
        ("post", f"/api/v1/users/{victim_pk}/temporary-password", {}),
        ("post", f"/api/v1/users/{victim_pk}/delete", {"confirm_user_id": "victim"}),
        ("get", f"/api/v1/users/{victim_pk}/sessions", None),
    ]
    for method, url, body in attempts:
        fn = getattr(intruder, method)
        r = fn(url, json=body) if body is not None else fn(url)
        assert r.status_code in (403, 404, 422), f"{method.upper()} {url} -> {r.status_code} {r.text}"

    # Nothing changed.
    assert owner.get(f"/api/v1/expenses/{e['id']}").json()["amount"] == "500.00"
    assert owner.get(f"/api/v1/investments/{inv['id']}").json()["name"] == "FD"
    assert owner.get("/api/v1/auth/me").status_code == 200
    # The budget survived: deleting it again as its own admin still works.
    assert admin.delete(f"/api/v1/budgets/{budget['id']}").status_code == 200
    # Bulk filters with foreign IDs only return the intruder's own (empty) data.
    r = intruder.get("/api/v1/expenses", params={"paid_by_id": victim_pk, "category_id": _cat(owner)})
    assert r.status_code == 200 and r.json()["total"] == 0


def test_security_headers_coep_corp_and_no_banner(client):
    api = client.browser()
    page = api.get("/dashboard.html")
    assert page.headers["cross-origin-resource-policy"] == "same-origin"
    assert page.headers["cross-origin-embedder-policy"] == "credentialless"
    assert page.headers["cross-origin-opener-policy"] == "same-origin-allow-popups"
    # Google Sign-In's iframe cannot satisfy COEP, so the sign-in page is exempt.
    login = api.get("/login.html")
    assert "cross-origin-embedder-policy" not in login.headers
    assert login.headers["cross-origin-resource-policy"] == "same-origin"
    me = api.get("/api/v1/auth/me")
    assert me.headers["x-robots-tag"] == "noindex, nofollow" and me.headers["cache-control"] == "no-store"


def test_uvicorn_server_banner_is_disabled(monkeypatch):
    import uvicorn

    from app import serve

    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: seen.update(kw))
    serve.main(["--no-migrate"])
    assert seen["server_header"] is False


def test_cross_site_requests_are_blocked_and_cors_is_closed(client):
    admin = client.super_admin()
    cat = _cat(admin)
    body = {"description": "Tea", "amount": "5.00", "expense_date": today().isoformat(), "category_id": cat}
    evil = {"Origin": "https://evil.example"}
    r = admin.post("/api/v1/expenses", json=body, headers=evil)
    assert r.status_code == 403 and r.json()["error"]["code"] == "ORIGIN_DENIED"
    assert admin.post("/api/v1/expenses", json=body, headers={"Origin": "null"}).status_code == 403
    # Login is CSRF-exempt, so the Origin check is what stops login-CSRF.
    anon = client.browser()
    assert anon.post("/api/v1/auth/login", json={"identifier": "x", "password": "y"}, headers=evil).status_code == 403
    # Same-origin calls work.
    assert admin.post("/api/v1/expenses", json=body, headers={"Origin": "http://testserver"}).status_code == 201
    # No CORS grant to other sites: no Access-Control-Allow-Origin header, preflight not approved.
    r = admin.get("/api/v1/auth/me", headers=evil)
    assert "access-control-allow-origin" not in r.headers
    pre = admin.client.options("/api/v1/expenses", headers={**evil, "Access-Control-Request-Method": "POST"})
    assert "access-control-allow-origin" not in pre.headers


@pytest.mark.parametrize("value", ["*", "https://a.example/path", "ftp://a.example", "https://*.example.com",
                                   "https://user:pw@a.example"])
def test_cors_origins_reject_wildcards_and_non_origins(value):
    from pydantic import ValidationError

    from app.core.config import Settings

    with pytest.raises(ValidationError):
        Settings(cors_origins=value)
    assert Settings(cors_origins="https://App.example.com/").cors_origins == ["https://app.example.com"]


def test_robots_sitemap_and_security_txt(client):
    api = client.browser()
    robots = api.get("/robots.txt")
    assert robots.status_code == 200 and robots.headers["content-type"].startswith("text/plain")
    assert "Disallow: /api/" in robots.text and "Disallow: /\n" in robots.text
    assert "Sitemap: http://testserver/sitemap.xml" in robots.text

    sm = api.get("/sitemap.xml")
    assert sm.status_code == 200 and sm.headers["content-type"].startswith("application/xml")
    assert "<loc>http://testserver/index.html</loc>" in sm.text and "dashboard" not in sm.text

    for url in ("/.well-known/security.txt", "/security.txt"):
        st = api.get(url)
        assert st.status_code == 200 and st.headers["content-type"].startswith("text/plain")
        fields = dict(line.split(": ", 1) for line in st.text.strip().splitlines())
        assert fields["Contact"].startswith("https://") and fields["Expires"].endswith("Z")
        assert fields["Canonical"] == "http://testserver/.well-known/security.txt"


def test_public_base_url_is_used_for_absolute_links(client):
    from app.core.config import get_settings

    s = get_settings()
    object.__setattr__(s, "public_base_url", "https://household.example.com")
    try:
        api = client.browser()
        assert "Sitemap: https://household.example.com/sitemap.xml" in api.get("/robots.txt").text
        assert "<loc>https://household.example.com/login.html</loc>" in api.get("/sitemap.xml").text
    finally:
        object.__setattr__(s, "public_base_url", None)


def test_frontend_files_are_revalidated_so_deploys_never_mix_old_and_new_scripts(client):
    api = client.browser()
    for path in ("/admin.html", "/js/ui.js", "/js/pages/admin.js", "/css/main.css"):
        r = api.get(path)
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", path
        # Revalidation is cheap: an unchanged file answers 304 with no body.
        again = api.get(path, headers={"If-None-Match": r.headers["etag"]})
        assert again.status_code == 304 and again.content == b"", path
    assert api.get("/api/v1/auth/me").headers["cache-control"] == "no-store"
    assert api.get("/robots.txt").headers["cache-control"] == "public, max-age=3600"


def test_source_maps_are_neither_referenced_nor_served(client, tmp_path):
    from app.core.config import get_settings
    from app.main import FrontendFiles

    frontend = get_settings().frontend_dir
    for script in frontend.rglob("*.js"):
        if "node_modules" not in script.parts:
            assert "sourceMappingURL" not in script.read_text(encoding="utf-8"), script
    api = client.browser()
    assert api.get("/vendor/chart.umd.min.js").status_code == 200
    assert api.get("/vendor/chart.umd.min.js.map").status_code == 404
    # Even a map file that ends up on disk is refused.
    (tmp_path / "app.js.map").write_text("{}")
    assert FrontendFiles(directory=tmp_path).lookup_path("app.js.map") == ("", None)
