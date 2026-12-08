"""Run the whole app with one command: ``uv run household`` (from the ``backend`` folder).

It brings the database schema up to date (``alembic upgrade head``) and then starts uvicorn
with HOST / PORT from ``.env``. It serves HTTPS directly when SSL_CERTFILE and SSL_KEYFILE
are set; otherwise put a TLS-terminating proxy such as Caddy in front of it.

Options: ``--reload`` (auto-restart on code changes), ``--no-migrate``, ``--host``, ``--port``.
Admin tasks remain available as ``uv run household-admin <command>`` (see app/cli.py).
"""

from __future__ import annotations

import argparse
import logging

import uvicorn

from app.core.config import BACKEND_DIR, get_settings

log = logging.getLogger("app.serve")


def migrate() -> None:
    """Apply pending Alembic migrations (safe to run every start; a no-op when up to date)."""
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    command.upgrade(cfg, "head")


def main(argv: list[str] | None = None) -> None:
    from app import container

    container.prepare()  # Docker only (HOUSEHOLD_DATA_DIR set): keys + built-in PostgreSQL
    s = get_settings()
    p = argparse.ArgumentParser(prog="household", description="Start the Household Expenses web app")
    p.add_argument("--host", default=s.host)
    p.add_argument("--port", type=int, default=s.port)
    p.add_argument("--reload", action="store_true", help="restart automatically when code changes (development)")
    p.add_argument("--no-migrate", action="store_true", help="skip 'alembic upgrade head' on start")
    a = p.parse_args(argv)

    if not a.no_migrate:
        print("Updating database schema ...", flush=True)
        migrate()

    kwargs: dict = {}
    if s.ssl_certfile and s.ssl_keyfile:
        kwargs = {"ssl_certfile": str(s.ssl_certfile), "ssl_keyfile": str(s.ssl_keyfile)}
    if a.reload:
        kwargs["reload"] = True
        kwargs["reload_dirs"] = [str(BACKEND_DIR / "app")]
    scheme = "https" if "ssl_certfile" in kwargs else "http"
    shown = "127.0.0.1" if a.host in ("0.0.0.0", "::") else a.host  # noqa: S104  # nosec B104
    print(f"Household Expenses is starting on {scheme}://{shown}:{a.port}  (Ctrl+C to stop)", flush=True)
    uvicorn.run("app.main:app", host=a.host, port=a.port, proxy_headers=True, forwarded_allow_ips=s.forwarded_allow_ips,
                log_level=s.log_level.lower(), access_log=False,
                server_header=False,  # no "Server: uvicorn" banner revealing the software
                **kwargs)


if __name__ == "__main__":
    main()
