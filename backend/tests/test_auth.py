"""Authentication, sessions, Remember Me, passwords, multi-email profiles, encryption."""

from __future__ import annotations

from sqlalchemy import text

from tests.conftest import PASSWORD


def test_password_hashing_is_argon2id():
    from app.core.security import hash_password, verify_password

    h = hash_password("Some!Passw0rd")
    assert h.startswith("$argon2id$")
    assert verify_password(h, "Some!Passw0rd")
    assert not verify_password(h, "wrong")


def test_register_creates_pending_user_who_cannot_access_finances(client):
    anon = client.browser()
    r = anon.post("/api/v1/auth/register", json={"user_id": "Dad.Sharma", "full_name": "Dad Sharma",
                                                 "email": "dad@example.com", "password": PASSWORD,
                                                 "confirm_password": PASSWORD, "date_of_birth": "1958-08-15"})
    assert r.status_code == 201, r.text
    assert r.json()["user"]["status"] == "PENDING"
    data = anon.login("dad.sharma")
    assert data["next"] == "/pending.html"
    me = anon.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["effective_role"] == "PENDING"
    r = anon.get("/api/v1/expenses")
    assert r.status_code == 403 and r.json()["error"]["code"] == "ACCOUNT_PENDING"
    # Admins are notified about the pending registration.
    admin = client.super_admin()
    notes = admin.get("/api/v1/notifications").json()["items"]
    assert any(n["type"] == "user.pending" for n in notes)
    # Approval grants access.
    pending = admin.get("/api/v1/users/pending").json()
    uid = next(u["id"] for u in pending if u["user_id"] == "dad.sharma")
    assert admin.post("/api/v1/users/approve", json={"user_pk": uid}).status_code == 200
    assert anon.get("/api/v1/expenses").status_code == 200


def test_registration_validation(client):
    anon = client.browser()
    base = {"user_id": "user1", "full_name": "User One", "email": "u1@example.com", "password": PASSWORD,
            "confirm_password": PASSWORD, "date_of_birth": "1990-01-31"}
    assert anon.post("/api/v1/auth/register", json={**base, "confirm_password": "x"}).status_code == 422
    assert anon.post("/api/v1/auth/register", json={**base, "password": "short", "confirm_password": "short"}).json()[
        "error"]["code"] == "WEAK_PASSWORD"
    assert anon.post("/api/v1/auth/register", json={**base, "user_id": "bad id!"}).status_code == 422
    assert anon.post("/api/v1/auth/register", json=base).status_code == 201
    r = anon.post("/api/v1/auth/register", json={**base, "email": "other@example.com"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "USER_ID_TAKEN"
    r = anon.post("/api/v1/auth/register", json={**base, "user_id": "user2", "email": "U1@Example.com"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "EMAIL_TAKEN"


def test_invalid_password_and_lockout(client):
    client.super_admin()
    anon = client.browser()
    for _ in range(5):
        r = anon.post("/api/v1/auth/login", json={"identifier": "superadmin", "password": "nope"})
        assert r.status_code == 401
    r = anon.post("/api/v1/auth/login", json={"identifier": "superadmin", "password": PASSWORD})
    assert r.status_code == 429 and r.json()["error"]["code"] == "ACCOUNT_LOCKED"


def test_temporary_password_forces_change(client):
    admin = client.super_admin()
    r = admin.post("/api/v1/users/create", json={"user_id": "mom", "full_name": "Mom", "email": "mom@example.com",
                                                 "role": "MEMBER", "status": "ACTIVE", "date_of_birth": "1962-11-02"})
    temp = r.json()["temporary_password"]
    mom = client.browser()
    assert mom.login("mom", temp)["next"] == "/profile.html?force=1"
    r = mom.get("/api/v1/expenses")
    assert r.status_code == 403 and r.json()["error"]["code"] == "PASSWORD_CHANGE_REQUIRED"
    assert mom.get("/api/v1/auth/me").status_code == 200
    r = mom.post("/api/v1/auth/change-password", json={"current_password": temp, "new_password": "N3w!Password",
                                                       "confirm_password": "N3w!Password"})
    assert r.status_code == 200, r.text
    assert mom.get("/api/v1/expenses").status_code == 200
    # The temporary password no longer works.
    assert client.browser().post("/api/v1/auth/login", json={"identifier": "mom", "password": temp}).status_code == 401


def test_remember_me_sets_persistent_cookies_only_when_requested(client):
    client.super_admin()
    b = client.browser()
    r = b.post("/api/v1/auth/login", json={"identifier": "superadmin", "password": PASSWORD, "remember_me": True})
    cookies = r.headers.get_list("set-cookie")
    refresh = next(c for c in cookies if c.startswith("hc_refresh="))
    assert "Max-Age=2592000" in refresh and "HttpOnly" in refresh and "Path=/api/v1/auth" in refresh
    b2 = client.browser()
    r = b2.post("/api/v1/auth/login", json={"identifier": "superadmin", "password": PASSWORD, "remember_me": False})
    refresh = next(c for c in r.headers.get_list("set-cookie") if c.startswith("hc_refresh="))
    assert "Max-Age" not in refresh  # session cookie: gone when the browser closes
    # Sessions are per browser: each sign-in is a separate session (setup login + these two).
    sessions = b.get("/api/v1/sessions").json()
    assert len(sessions) == 3 and sum(s["current"] for s in sessions) == 1


def test_refresh_token_rotation_and_reuse_detection(client):
    client.super_admin()
    b = client.browser()
    b.login("superadmin", remember_me=True)
    old = b.client.cookies.get("hc_refresh")
    r = b.post("/api/v1/auth/refresh")
    assert r.status_code == 200
    new = b.client.cookies.get("hc_refresh")
    assert new and new != old
    # Replaying the old token after the grace window revokes the session (theft detection).
    from app.database.session import SessionLocal

    async def age_session():
        async with SessionLocal() as db:
            await db.execute(text("UPDATE user_sessions SET last_used_at = last_used_at - interval '5 minutes'"))
            await db.commit()
    client.call(age_session)
    attacker = client.browser()
    attacker.client.cookies.set("hc_refresh", old, path="/api/v1/auth")
    attacker.client.cookies.set("hc_csrf", "attacker-csrf", path="/")
    r = attacker.post("/api/v1/auth/refresh")
    assert r.status_code == 401 and r.json()["error"]["code"] == "SESSION_INVALID"
    assert b.post("/api/v1/auth/refresh").status_code == 401  # whole session revoked


def test_csrf_required_for_cookie_authenticated_writes(client):
    b = client.super_admin()
    r = b.client.post("/api/v1/auth/logout-all")  # no X-CSRF-Token header
    assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_FAILED"


def test_logout_and_logout_all_and_session_revoke(client):
    client.super_admin()
    a, b = client.browser(), client.browser()
    a.login("superadmin")
    b.login("superadmin")
    sessions = a.get("/api/v1/sessions").json()
    other = next(s for s in sessions if not s["current"])
    assert a.delete(f"/api/v1/sessions/{other['id']}").status_code == 200
    assert b.get("/api/v1/auth/me").status_code == 401
    assert a.post("/api/v1/auth/logout").status_code == 200
    assert a.get("/api/v1/auth/me").status_code == 401
    c, d = client.browser(), client.browser()
    c.login("superadmin")
    d.login("superadmin")
    assert c.post("/api/v1/auth/logout-all").status_code == 200
    assert d.get("/api/v1/auth/me").status_code == 401


def test_session_expiry_requires_login(client):
    client.super_admin()
    b = client.browser()
    b.login("superadmin")
    from app.database.session import SessionLocal

    async def expire():
        async with SessionLocal() as db:
            await db.execute(text("UPDATE user_sessions SET expires_at = now() - interval '1 minute'"))
            await db.commit()
    client.call(expire)
    assert b.get("/api/v1/auth/me").status_code == 401
    assert b.post("/api/v1/auth/refresh").status_code == 401


def test_google_login_registers_pending_and_links_existing(client, monkeypatch):
    from app.services import auth_service

    async def fake_verify(credential):
        return {"sub": "google-123", "email": credential, "email_verified": True, "name": "G User",
                "iss": "accounts.google.com"}
    monkeypatch.setattr(auth_service, "verify_google_credential", fake_verify)
    b = client.browser()
    r = b.post("/api/v1/auth/google", json={"credential": "newperson@example.com" + "x" * 10})
    assert r.status_code == 200 and r.json()["user"]["status"] == "PENDING"
    # Bootstrap super admin (no password yet) signs in with Google using the configured email.
    b2 = client.browser()
    monkeypatch.setattr(auth_service, "verify_google_credential", lambda c: _coro(
        {"sub": "google-owner", "email": "owner@example.com", "email_verified": True, "iss": "accounts.google.com"}))
    r = b2.post("/api/v1/auth/google", json={"credential": "x" * 30})
    assert r.status_code == 200 and r.json()["user"]["role"] == "SUPER_ADMIN"
    assert b2.get("/api/v1/expenses").status_code == 200


async def _coro(v):
    return v


def test_google_login_disabled_when_not_configured(client, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "google_client_id", None)
    r = client.browser().post("/api/v1/auth/google", json={"credential": "x" * 30})
    assert r.status_code == 503


def test_emails_are_encrypted_at_rest_and_any_email_can_sign_in(client):
    admin = client.super_admin()
    client.make_user(admin, "ravi", email="ravi.old@example.com")
    from app.database.session import SessionLocal

    async def raw():
        async with SessionLocal() as db:
            rows = (await db.execute(text("SELECT email_ciphertext, email_hash FROM user_emails"))).all()
            dump = (await db.execute(text("SELECT string_agg(details::text, ' ') FROM audit_logs"))).scalar() or ""
            notes = (await db.execute(text("SELECT string_agg(message, ' ') FROM notifications"))).scalar() or ""
            attempts = (await db.execute(text("SELECT string_agg(identifier, ' ') FROM login_attempts"))).scalar() or ""
        return rows, dump + notes + attempts
    rows, other_text = client.call(raw)
    assert rows and all("@" not in c and c.startswith("v1:") for c, _ in rows)
    assert "ravi.old@example.com" not in other_text and "owner@example.com" not in other_text
    # Admin attaches a new email; both emails sign in to the same account.
    users = admin.get("/api/v1/users").json()
    ravi = next(u for u in users if u["user_id"] == "ravi")
    r = admin.post(f"/api/v1/users/{ravi['id']}/emails", json={"email": "ravi.new@example.com", "make_primary": True})
    assert r.status_code == 200 and r.json()["email"] == "ravi.new@example.com"
    assert {e["email"] for e in r.json()["emails"]} == {"ravi.old@example.com", "ravi.new@example.com"}
    assert client.browser().login("ravi.new@example.com")["user"]["user_id"] == "ravi"
    assert client.browser().login("RAVI.OLD@example.com")["user"]["user_id"] == "ravi"


def test_admin_merges_duplicate_pending_registration_email(client):
    admin = client.super_admin()
    client.make_user(admin, "nani", email="nani.old@example.com")
    anon = client.browser()
    anon.post("/api/v1/auth/register", json={"user_id": "nani2", "full_name": "Nani Again", "email": "nani.new@example.com",
                                             "password": PASSWORD, "confirm_password": PASSWORD,
                                             "date_of_birth": "1950-04-10"})
    nani = next(u for u in admin.get("/api/v1/users").json() if u["user_id"] == "nani")
    r = admin.post(f"/api/v1/users/{nani['id']}/emails", json={"email": "nani.new@example.com"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "EMAIL_ON_PENDING_DUPLICATE"
    r = admin.post(f"/api/v1/users/{nani['id']}/emails", json={"email": "nani.new@example.com",
                                                                "merge_pending_duplicate": True})
    assert r.status_code == 200
    dup = next(u for u in admin.get("/api/v1/users").json() if u["user_id"] == "nani2")
    assert dup["status"] == "REJECTED"
    assert client.browser().login("nani.new@example.com")["user"]["user_id"] == "nani"


def test_forgot_password_admin_assisted_reset_code(client):
    admin = client.super_admin()
    client.make_user(admin, "kid", email="kid@example.com")
    anon = client.browser()
    assert anon.post("/api/v1/auth/forgot-password", json={"identifier": "kid@example.com"}).status_code == 202
    assert anon.post("/api/v1/auth/forgot-password", json={"identifier": "nobody"}).status_code == 202
    resets = admin.get("/api/v1/users/password-resets").json()
    assert resets and resets[0]["user"]["user_id"] == "kid"
    kid_pk = resets[0]["user"]["id"]
    code = admin.post(f"/api/v1/users/{kid_pk}/reset-code").json()["reset_code"]
    bad = anon.post("/api/v1/auth/reset-password", json={"identifier": "kid", "code": "WRONG-CODE",
                                                         "new_password": "Brand!New1pass", "confirm_password": "Brand!New1pass"})
    assert bad.status_code == 422
    ok = anon.post("/api/v1/auth/reset-password", json={"identifier": "kid", "code": code,
                                                        "new_password": "Brand!New1pass", "confirm_password": "Brand!New1pass"})
    assert ok.status_code == 200, ok.text
    assert client.browser().login("kid", "Brand!New1pass")
    # Codes are single-use.
    again = anon.post("/api/v1/auth/reset-password", json={"identifier": "kid", "code": code,
                                                           "new_password": "Other!New1pass", "confirm_password": "Other!New1pass"})
    assert again.status_code == 422


def test_profile_update_and_public_config_uses_ist(client):
    admin = client.super_admin()
    r = admin.patch("/api/v1/auth/me", json={"full_name": "Owner Person", "phone": "+91 98765 43210"})
    assert r.status_code == 200 and r.json()["full_name"] == "Owner Person"
    cfg = client.browser().get("/api/v1/config/public").json()
    assert cfg["timezone"] == "Asia/Kolkata" and cfg["now"].endswith("+05:30")
    from app.core.timeutils import today

    assert cfg["today"] == today().isoformat()
