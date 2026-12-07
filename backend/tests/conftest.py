"""Test fixtures. Tests run against a real PostgreSQL server.

Set TEST_DATABASE_URL to a server where the test user may CREATE DATABASE, e.g.
    postgresql://housecost:housecost_dev@localhost:55432/postgres
A fresh database is created for the session, migrated with Alembic, and each test
starts from truncated tables + a fresh bootstrap.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import uuid
from pathlib import Path

import pytest

ADMIN_URL = os.environ.get("TEST_DATABASE_URL", "postgresql://housecost:housecost_dev@localhost:55432/postgres")
DB_NAME = f"housecost_test_{uuid.uuid4().hex[:8]}"
_base = ADMIN_URL.rsplit("/", 1)[0]
TEST_URL = f"{_base}/{DB_NAME}"
STORAGE = Path(tempfile.mkdtemp(prefix="housecost-test-"))

os.environ.update({
    "ENVIRONMENT": "test", "DATABASE_URL": TEST_URL, "STORAGE_BACKEND": "local", "STORAGE_DIR": str(STORAGE),
    "SECRET_KEY": "test-secret-key-0123456789abcdef0123456789abcdef",
    "EMAIL_ENCRYPTION_KEY": "q1Qx9V0bHk3c6yJp2wXr7tLmN4sA8dEfG5hJkLzXcVw=",
    "SUPER_ADMIN_USER_ID": "superadmin", "SUPER_ADMIN_EMAIL": "owner@example.com",
    "WORKER_ENABLED": "false", "AUTH_RATE_LIMIT_PER_MINUTE": "1000", "LOG_LEVEL": "ERROR",
    "GOOGLE_CLIENT_ID": "test-client-id.apps.googleusercontent.com", "NEON_AUTH_URL": "", "NEON_AUTH_JWKS_URL": "",
    "GOOGLE_SERVICE_ACCOUNT_FILE": "", "COOKIE_SECURE": "false", "FORCE_HTTPS": "false", "SSL_CERTFILE": "",
    "SSL_KEYFILE": "", "DATABASE_SSL_VERIFY": "false", "S3_BUCKET": "",
    "SHEETS_BATCH_WINDOW_SECONDS": "0", "SHEETS_MIN_REQUEST_INTERVAL_SECONDS": "0",
})

from sqlalchemy import text  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.database import session as db_session  # noqa: E402
from app.database.base import Base  # noqa: E402

PASSWORD = "Str0ng!Passw0rd"


async def _admin_exec(sql: str) -> None:
    engine = db_session.make_async_engine(ADMIN_URL, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    async with engine.connect() as conn:
        await conn.execute(text(sql))
    await engine.dispose()


def _migrate() -> None:
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    cfg.attributes["url"] = TEST_URL
    cfg.attributes["skip_logging"] = True
    command.upgrade(cfg, "head")


@pytest.fixture(scope="session", autouse=True)
def database():
    get_settings.cache_clear()
    asyncio.run(_admin_exec(f'CREATE DATABASE "{DB_NAME}"'))
    _migrate()
    yield
    asyncio.run(_admin_exec(f'DROP DATABASE IF EXISTS "{DB_NAME}" WITH (FORCE)'))


async def _reset() -> None:
    engine = db_session.make_async_engine(TEST_URL, poolclass=NullPool)
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    await engine.dispose()


@pytest.fixture()
def app(database):
    asyncio.run(_reset())
    db_session.set_engine(db_session.make_async_engine(TEST_URL, poolclass=NullPool))
    from app.integrations.google_sheets import client as sheets_client
    from app.main import create_app

    sheets_client.set_client_factory(None)
    return create_app()


class Api:
    """A signed-in (or anonymous) browser: own cookie jar + CSRF header handling."""

    def __init__(self, app):
        from fastapi.testclient import TestClient

        self.client = TestClient(app)

    def _headers(self, headers=None):
        h = dict(headers or {})
        csrf = self.client.cookies.get("hc_csrf")
        if csrf:
            h["X-CSRF-Token"] = csrf
        return h

    def get(self, url, **kw):
        return self.client.get(url, **kw)

    def post(self, url, json=None, headers=None, **kw):
        return self.client.post(url, json=json, headers=self._headers(headers), **kw)

    def put(self, url, json=None, **kw):
        return self.client.put(url, json=json, headers=self._headers(), **kw)

    def patch(self, url, json=None, **kw):
        return self.client.patch(url, json=json, headers=self._headers(), **kw)

    def delete(self, url, **kw):
        return self.client.delete(url, headers=self._headers(), **kw)

    def login(self, identifier, password=PASSWORD, remember_me=False):
        r = self.post("/api/v1/auth/login", json={"identifier": identifier, "password": password,
                                                  "remember_me": remember_me})
        assert r.status_code == 200, r.text
        return r.json()


@pytest.fixture()
def client(app):
    """Runs the app lifespan (bootstrap) once and returns a factory for browser sessions."""
    from fastapi.testclient import TestClient

    with TestClient(app) as tc:
        portal = tc.portal

        def run(coro_fn, *args):
            return portal.call(coro_fn, *args)

        yield Harness(app, run, tc)


class Harness:
    def __init__(self, app, run, tc):
        self.app, self.run, self.tc = app, run, tc

    def browser(self) -> Api:
        api = Api(self.app)
        return api

    # ----- data helpers executed in the app's event loop
    def set_password(self, user_id: str, password: str = PASSWORD, must_change: bool = False):
        async def _go():
            from app.core.security import hash_password
            from app.database.session import SessionLocal
            from app.repositories import user_repository as users

            async with SessionLocal() as db:
                u = await users.by_login_id(db, user_id)
                u.password_hash = hash_password(password)
                u.must_change_password = must_change
                await db.commit()
        self.run(_go)

    def super_admin(self) -> Api:
        self.set_password("superadmin")
        b = self.browser()
        b.login("superadmin")
        return b

    def make_user(self, admin: Api, user_id: str, *, role: str = "MEMBER", household_id: int | None = None,
                  email: str | None = None) -> Api:
        r = admin.post("/api/v1/users/create", json={"user_id": user_id, "full_name": user_id.title() + " User",
                                                     "email": email or f"{user_id}@example.com",
                                                     "temporary_password": "Temp!Passw0rd1", "role": role,
                                                     "status": "ACTIVE", "household_id": household_id,
                                                     "date_of_birth": "1985-03-20"})
        assert r.status_code == 201, r.text
        self.set_password(user_id)
        b = self.browser()
        b.login(user_id)
        return b

    def call(self, coro_fn, *args):
        return self.run(coro_fn, *args)
