"""Async engine and session factory (SQLAlchemy 2.x + asyncpg on PostgreSQL)."""

from __future__ import annotations

import ssl as ssl_lib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import get_settings

_engine: AsyncEngine | None = None
_factory: async_sessionmaker[AsyncSession] | None = None


def to_async_url(url: str) -> str:
    for prefix in ("postgresql+psycopg://", "postgresql+psycopg2://", "postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix):]
    return url


LIBPQ_ONLY = {"sslmode", "channel_binding", "sslrootcert", "sslcert", "sslkey", "target_session_attrs",
              "gssencmode", "options", "application_name"}


def split_libpq_options(url: str) -> tuple[str, dict]:
    """asyncpg does not understand libpq query options (e.g. Neon's ?sslmode=require&channel_binding=require).
    Translate them into asyncpg connect_args and strip them from the URL."""
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    connect_args: dict = {}
    sslmode = query.pop("sslmode", None)
    root_cert = query.pop("sslrootcert", None)
    if sslmode and sslmode != "disable":
        if get_settings().database_ssl_verify or sslmode in ("verify-ca", "verify-full"):
            # Encrypted AND authenticated: certificate chain + hostname are verified
            # (stronger than libpq's sslmode=require, equivalent to verify-full).
            ctx = ssl_lib.create_default_context(cafile=root_cert) if root_cert else ssl_lib.create_default_context()
            ctx.minimum_version = ssl_lib.TLSVersion.TLSv1_2
            connect_args["ssl"] = ctx
        else:
            connect_args["ssl"] = "require"  # encrypted, certificate not verified
    elif sslmode == "disable":
        connect_args["ssl"] = False
    for key in LIBPQ_ONLY:
        query.pop(key, None)  # channel_binding: asyncpg negotiates SCRAM itself; TLS is still required
    host = parts.hostname or ""
    if "-pooler" in host or "pgbouncer" in host:
        # PgBouncer (transaction pooling) cannot keep asyncpg's named prepared statements.
        connect_args["statement_cache_size"] = 0
        connect_args["prepared_statement_name_func"] = lambda: f"__asyncpg_{uuid.uuid4().hex}__"
    return urlunsplit(parts._replace(query=urlencode(query))), connect_args


def make_async_engine(url: str, **kwargs) -> AsyncEngine:
    url = to_async_url(url)
    if not url.startswith("postgresql+asyncpg://"):
        raise RuntimeError("DATABASE_URL must be a PostgreSQL URL, e.g. postgresql+asyncpg://user:pass@localhost:5432/db")
    url, connect_args = split_libpq_options(url)
    opts = {"pool_size": 5, "max_overflow": 5, "pool_pre_ping": True, "pool_recycle": 300,
            "connect_args": connect_args}
    opts.update(kwargs)
    if opts.get("poolclass") is not None:  # e.g. NullPool: no pool sizing options
        for k in ("pool_size", "max_overflow", "pool_recycle"):
            opts.pop(k, None)
    return create_async_engine(url, **opts)


def get_engine() -> AsyncEngine:
    global _engine, _factory
    if _engine is None:
        settings = get_settings()
        settings.ensure_dirs()
        _engine = make_async_engine(settings.database_url)
        _factory = async_sessionmaker(_engine, expire_on_commit=False, autoflush=False)
    return _engine


def set_engine(engine: AsyncEngine) -> None:
    """Used by tests to point the app at a dedicated test database."""
    global _engine, _factory
    _engine = engine
    _factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


async def dispose_engine() -> None:
    global _engine, _factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _factory = None


def SessionLocal() -> AsyncSession:  # noqa: N802 - factory-style name
    get_engine()
    assert _factory is not None
    return _factory()


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as db:
        yield db


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as db:
        try:
            yield db
            await db.commit()
        except Exception:
            await db.rollback()
            raise
