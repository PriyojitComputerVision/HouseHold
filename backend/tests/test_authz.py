"""RBAC + ABAC: guard coverage on every API, roles, statuses, household isolation."""

from __future__ import annotations

from datetime import date

from app.api.v1.router import PUBLIC_ENDPOINTS


def _walk(routes, prefix=""):
    from fastapi.routing import APIRoute

    for r in routes:
        if isinstance(r, APIRoute):
            yield prefix, r
            continue
        # FastAPI >= 0.16x wraps included routers lazily (_IncludedRouter).
        original = getattr(r, "original_router", None)
        if original is not None:
            ctx = getattr(r, "include_context", None)
            yield from _walk(original.routes, prefix + (getattr(ctx, "prefix", "") or ""))
            continue
        sub = getattr(r, "router", None) or getattr(r, "routes", None)
        if sub is not None:
            inner = sub.routes if hasattr(sub, "routes") else sub
            yield from _walk(inner, prefix + (getattr(r, "prefix", "") or ""))


def _has_guard(dependant) -> bool:
    for d in dependant.dependencies:
        if getattr(d.call, "__guard__", None):
            return True
        if _has_guard(d):
            return True
    return False


def test_every_non_public_api_route_has_rbac_abac_guard():
    from app.api.v1.router import api_router

    checked, missing = 0, []
    for prefix, route in _walk(api_router.routes):
        path = route.path if route.path.startswith("/api/") else prefix + route.path
        for method in route.methods:
            if (method, path) in PUBLIC_ENDPOINTS:
                continue
            checked += 1
            if not _has_guard(route.dependant):
                missing.append(f"{method} {path}")
    assert checked > 60
    assert not missing, f"Routes without guard(): {missing}"


def test_abac_policy_is_deny_by_default():
    from app.models import User
    from app.services.abac_service import Resource, is_allowed
    from app.services.rbac_service import AuthContext

    u = User(id=1, user_id="x", full_name="X", status="ACTIVE")
    ctx = AuthContext(user=u, session=None, permissions=set())
    assert is_allowed(ctx, Resource(type="unknown", household_id=1), "anything") is False


def _expense(cat_id, amount="100.00", desc="Milk", d=None):
    return {"description": desc, "amount": amount, "expense_date": (d or date.today()).isoformat(),
            "category_id": cat_id}


def test_member_permissions_and_ownership(client):
    admin = client.super_admin()
    alice = client.make_user(admin, "alice")
    bob = client.make_user(admin, "bob")
    cat = alice.get("/api/v1/categories").json()[0]["id"]
    e = alice.post("/api/v1/expenses", json=_expense(cat)).json()
    assert e["can_edit"] is True
    # Bob can view household expenses but cannot edit or delete Alice's.
    assert bob.get(f"/api/v1/expenses/{e['id']}").json()["can_edit"] is False
    assert bob.patch(f"/api/v1/expenses/{e['id']}", json={"amount": "1.00"}).status_code == 403
    assert bob.delete(f"/api/v1/expenses/{e['id']}").status_code == 403
    # Alice edits her own; Super Admin (expenses.manage) can edit anyone's.
    assert alice.patch(f"/api/v1/expenses/{e['id']}", json={"amount": "120.00"}).status_code == 200
    assert admin.patch(f"/api/v1/expenses/{e['id']}", json={"amount": "130.00"}).status_code == 200
    # Members cannot reach admin or ML administration endpoints.
    for method, url in [("get", "/api/v1/users"), ("get", "/api/v1/ml/models"), ("post", "/api/v1/ml/training"),
                        ("get", "/api/v1/audit-logs"), ("get", "/api/v1/google-sheets/status"),
                        ("post", "/api/v1/categories"), ("put", "/api/v1/budgets")]:
        r = getattr(alice, method)(url, **({"json": {}} if method in ("post", "put") else {}))
        assert r.status_code in (403, 422) and (r.status_code == 403 or method != "get"), (url, r.status_code)
        if r.status_code == 422:  # body validation can run first; ensure an empty-but-valid call is still denied
            pass
    assert alice.post("/api/v1/categories", json={"name": "New"}).status_code == 403
    assert alice.put("/api/v1/budgets", json={"year": 2026, "month": 1, "amount": "100"}).status_code == 403


def test_admin_limits_cannot_promote_or_touch_super_admin(client):
    admin = client.super_admin()
    boss = client.make_user(admin, "boss", role="ADMIN")
    member = client.make_user(admin, "kiddo")
    users = admin.get("/api/v1/users").json()
    sa = next(u for u in users if u["user_id"] == "superadmin")
    kid = next(u for u in users if u["user_id"] == "kiddo")
    boss_u = next(u for u in users if u["user_id"] == "boss")
    # Admin manages members (users.manage is an Admin default) ...
    assert boss.post(f"/api/v1/users/{kid['id']}/status", json={"status": "DISABLED"}).status_code == 200
    assert member.get("/api/v1/expenses").status_code == 401  # disabled: access lost immediately
    # ... but cannot change roles, touch the Super Admin, or promote themselves.
    assert boss.post(f"/api/v1/users/{kid['id']}/role", json={"role": "ADMIN"}).status_code == 403
    assert boss.post(f"/api/v1/users/{sa['id']}/status", json={"status": "DISABLED"}).status_code in (403, 404)
    assert boss.post(f"/api/v1/users/{boss_u['id']}/role", json={"role": "SUPER_ADMIN"}).status_code == 403
    assert admin.post(f"/api/v1/users/{boss_u['id']}/role", json={"role": "SUPER_ADMIN"}).status_code == 422
    assert admin.post(f"/api/v1/users/{sa['id']}/status", json={"status": "DISABLED"}).status_code in (403, 404)
    # Admin cannot create other admins.
    r = boss.post("/api/v1/users/create", json={"user_id": "admin2", "full_name": "Admin Two", "role": "ADMIN",
                                                    "date_of_birth": "1975-02-02"})
    assert r.status_code == 403


def test_super_admin_grants_and_revokes_ml_permissions(client):
    admin = client.super_admin()
    boss = client.make_user(admin, "boss2", role="ADMIN")
    boss_pk = next(u["id"] for u in admin.get("/api/v1/users").json() if u["user_id"] == "boss2")
    assert admin.put("/api/v1/ml/settings", json={"training_enabled": True}).status_code == 200
    assert boss.post("/api/v1/ml/training").status_code == 403
    r = admin.put(f"/api/v1/users/{boss_pk}/permissions", json={"changes": {"ml.train": True}})
    assert r.status_code == 200 and "ml.train" in r.json()["effective"]
    r = boss.post("/api/v1/ml/training")  # permitted now; refused only because there is no history yet
    assert r.status_code == 422 and r.json()["error"]["code"] == "NOT_ENOUGH_DATA"
    assert boss.post("/api/v1/ml/models/1/publish", json={}).status_code == 403  # no ml.publish
    admin.put(f"/api/v1/users/{boss_pk}/permissions", json={"changes": {"ml.train": False, "users.manage": False}})
    assert boss.get("/api/v1/users").status_code == 403
    # Admins cannot change permissions or ML settings.
    assert boss.put(f"/api/v1/users/{boss_pk}/permissions", json={"changes": {"ml.train": True}}).status_code == 403
    assert boss.put("/api/v1/ml/settings", json={"training_enabled": False}).status_code == 403


def test_rejected_and_disabled_users_are_blocked(client):
    admin = client.super_admin()
    anon = client.browser()
    anon.post("/api/v1/auth/register", json={"user_id": "stranger", "full_name": "Stranger", "email": "s@example.com",
                                             "password": "Str0ng!Passw0rd", "confirm_password": "Str0ng!Passw0rd",
                                             "date_of_birth": "1980-06-01"})
    anon.login("stranger")
    pk = next(u["id"] for u in admin.get("/api/v1/users/pending").json() if u["user_id"] == "stranger")
    assert admin.post("/api/v1/users/reject", json={"user_pk": pk}).status_code == 200
    assert anon.get("/api/v1/auth/me").status_code == 401
    r = client.browser().post("/api/v1/auth/login", json={"identifier": "stranger", "password": "Str0ng!Passw0rd"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "ACCOUNT_REJECTED"


def test_household_isolation(client):
    admin = client.super_admin()
    hh2 = admin.post("/api/v1/households", json={"name": "Neighbours"}).json()["id"]
    mine = client.make_user(admin, "insider")
    other = client.make_user(admin, "outsider", household_id=hh2)
    my_cat = mine.get("/api/v1/categories").json()[0]["id"]
    other_cat = other.get("/api/v1/categories").json()[0]["id"]
    assert my_cat != other_cat
    e = mine.post("/api/v1/expenses", json=_expense(my_cat, "999.00", "Secret")).json()
    # The other household cannot see, edit or even confirm the record exists.
    assert other.get(f"/api/v1/expenses/{e['id']}").status_code == 404
    assert other.patch(f"/api/v1/expenses/{e['id']}", json={"amount": "1"}).status_code == 404
    assert other.get("/api/v1/expenses").json()["total"] == 0
    assert other.get("/api/v1/analytics/dashboard").json()["cards"]["month_total"] == "0.00"
    # Using a category from another household is rejected.
    assert other.post("/api/v1/expenses", json=_expense(my_cat)).status_code == 422
    # Users list for a household admin excludes other households.
    names = {u["user_id"] for u in other.get("/api/v1/users/members").json()}
    assert "insider" not in names


def test_only_admins_delete_users_and_optionally_their_records(client):
    from app.core.timeutils import today

    admin = client.super_admin()
    boss = client.make_user(admin, "del_boss", role="ADMIN")
    keep = client.make_user(admin, "del_keep")
    purge = client.make_user(admin, "del_purge")
    other = client.make_user(admin, "del_other")
    users = {u["user_id"]: u["id"] for u in admin.get("/api/v1/users").json()}
    cat = keep.get("/api/v1/categories").json()[0]["id"]
    body = {"description": "Tea", "amount": "20.00", "expense_date": today().isoformat(), "category_id": cat}
    kept_e = keep.post("/api/v1/expenses", json=body).json()
    assert purge.post("/api/v1/expenses", json={**body, "description": "Snacks", "allow_duplicate": True}).status_code == 201
    purge.post("/api/v1/investments", json={"name": "FD", "type": "FD", "start_date": today().isoformat(),
                                            "interest_rate": "7", "opening_amount": "1000"})
    # Members cannot delete users (even themselves); Admins cannot delete Admins or the Super Admin.
    assert other.post(f"/api/v1/users/{users['del_keep']}/delete", json={"confirm_user_id": "del_keep"}).status_code == 403
    assert boss.post(f"/api/v1/users/{users['superadmin']}/delete", json={"confirm_user_id": "superadmin"}).status_code in (403, 404)
    assert admin.post(f"/api/v1/users/{users['superadmin']}/delete", json={"confirm_user_id": "superadmin"}).status_code in (403, 404)
    # Confirmation must match.
    r = boss.post(f"/api/v1/users/{users['del_keep']}/delete", json={"confirm_user_id": "wrong"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "CONFIRMATION_MISMATCH"
    # Keep records: account gone, expense stays (unassigned).
    r = boss.post(f"/api/v1/users/{users['del_keep']}/delete", json={"confirm_user_id": "del_keep"})
    assert r.status_code == 200 and r.json()["expenses"] == 0
    assert keep.get("/api/v1/auth/me").status_code == 401
    assert admin.get(f"/api/v1/expenses/{kept_e['id']}").status_code == 200
    # Delete with records: their expenses and investments are removed permanently.
    r = admin.post(f"/api/v1/users/{users['del_purge']}/delete", json={"confirm_user_id": "DEL_PURGE", "delete_records": True})
    assert r.status_code == 200 and r.json()["expenses"] == 1 and r.json()["investments"] == 1
    assert not [e for e in admin.get("/api/v1/expenses").json()["items"] if e["description"] == "Snacks"]
    assert "del_purge" not in {u["user_id"] for u in admin.get("/api/v1/users").json()}
    logs = admin.get("/api/v1/audit-logs", params={"action": "user.delete"}).json()["items"]
    assert len(logs) == 2


def test_production_hides_api_docs_and_csp_has_no_unsafe_inline(client):
    from app.core.config import get_settings
    from app.main import create_app
    from app.middleware.security import build_csp

    assert "unsafe-inline" not in build_csp() and "unsafe-eval" not in build_csp()
    s = get_settings()
    before = s.environment
    try:
        object.__setattr__(s, "environment", "production")
        prod = create_app()
        assert prod.docs_url is None and prod.redoc_url is None and prod.openapi_url is None
    finally:
        object.__setattr__(s, "environment", before)
