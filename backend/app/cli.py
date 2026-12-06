"""Command-line administration.

    uv run household-admin gen-secrets          # print SECRET_KEY / EMAIL_ENCRYPTION_KEY values
    uv run household-admin bootstrap            # seed roles + create the Super Admin from .env (idempotent)
    uv run household-admin set-password USER_ID # set a password interactively (forces change if --temporary)
    uv run household-admin unlock USER_ID       # clear a login lockout
    uv run household-admin backup               # pg_dump to STORAGE_DIR/backups (requires pg_dump on PATH)
    uv run household-admin restore FILE         # pg_restore a backup (asks for confirmation)
    uv run household-admin verify-backup FILE   # list the contents of a backup to verify it is readable
    uv run household-admin check                # test DB, storage and encryption configuration
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import secrets
import shutil
import subprocess  # nosec B404 - runs pg_dump/pg_restore with fixed argument lists
import sys
from urllib.parse import urlsplit, urlunsplit

from app.core import crypto
from app.core.config import get_settings
from app.core.timeutils import now_local


def _plain_pg_url() -> str:
    """libpq URL for pg_dump/pg_restore (drops the +asyncpg driver suffix)."""
    url = get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://")
    parts = urlsplit(url)
    return urlunsplit(parts)


async def _bootstrap() -> None:
    from app.database.session import SessionLocal, dispose_engine
    from app.services import bootstrap_service

    async with SessionLocal() as db:
        admin = await bootstrap_service.run(db)
    await dispose_engine()
    if admin:
        print(f"Super Admin ready: {admin.user_id}")
        print("If the account has no password yet, run: uv run household-admin set-password", admin.user_id)
    else:
        print("Set SUPER_ADMIN_USER_ID and SUPER_ADMIN_EMAIL in .env, then run bootstrap again.")


async def _set_password(user_id: str, temporary: bool) -> None:
    from app.core.security import hash_password, password_problems
    from app.core.timeutils import utcnow
    from app.database.session import SessionLocal, dispose_engine
    from app.repositories import user_repository as users
    from app.services import audit_service, session_service

    pwd = getpass.getpass("New password: ")
    if pwd != getpass.getpass("Confirm password: "):
        sys.exit("Passwords do not match.")
    problems = password_problems(pwd, user_id=user_id)
    if problems:
        sys.exit("\n".join(problems))
    async with SessionLocal() as db:
        user = await users.by_login_id(db, user_id)
        if user is None:
            sys.exit(f"No user with User ID '{user_id}'.")
        user.password_hash = await asyncio.to_thread(hash_password, pwd)
        user.must_change_password = temporary
        user.password_changed_at = utcnow()
        user.failed_login_count = 0
        user.locked_until = None
        await session_service.revoke_all(db, user.id, "password_set_cli")
        audit_service.log(db, "cli.set_password", entity_type="user", entity_id=user.id,
                          details={"temporary": temporary})
        await db.commit()
    await dispose_engine()
    print("Password updated." + (" The user must change it at next sign-in." if temporary else ""))


async def _unlock(user_id: str) -> None:
    from app.database.session import SessionLocal, dispose_engine
    from app.repositories import user_repository as users

    async with SessionLocal() as db:
        user = await users.by_login_id(db, user_id)
        if user is None:
            sys.exit(f"No user with User ID '{user_id}'.")
        user.locked_until = None
        user.failed_login_count = 0
        await db.commit()
    await dispose_engine()
    print("Account unlocked.")


async def _check() -> None:
    from sqlalchemy import text

    from app.core.storage import storage
    from app.database.session import SessionLocal, dispose_engine

    async with SessionLocal() as db:
        version = (await db.execute(text("select version()"))).scalar()
        rev = (await db.execute(text("select version_num from alembic_version"))).scalar()
    await dispose_engine()
    print(f"Database: OK ({version.split(',')[0]}), migration {rev}")
    st = storage()
    await st.put("healthcheck/cli.txt", b"ok", "text/plain")
    assert await st.get("healthcheck/cli.txt") == b"ok"
    await st.delete("healthcheck/cli.txt")
    print(f"Storage: OK ({st.name})")
    token = crypto.encrypt("check@example.com")
    assert crypto.decrypt(token) == "check@example.com"
    print("Email encryption: OK")


def _backup() -> None:
    exe = shutil.which("pg_dump")
    if not exe:
        sys.exit("pg_dump not found. Install the PostgreSQL client tools and add them to PATH.")
    out_dir = get_settings().backups_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"housecost-{now_local():%Y%m%d-%H%M%S}.dump"
    subprocess.run([exe, "--format=custom", "--no-owner", "--no-privileges", f"--file={target}",  # noqa: S603  # nosec B603
                    f"--dbname={_plain_pg_url()}"], check=True)
    _verify(str(target))
    print(f"Backup written: {target}")


def _verify(path: str) -> None:
    exe = shutil.which("pg_restore")
    if not exe:
        sys.exit("pg_restore not found. Install the PostgreSQL client tools.")
    res = subprocess.run([exe, "--list", path], check=True, capture_output=True, text=True)  # noqa: S603  # nosec B603
    tables = sum(1 for line in res.stdout.splitlines() if " TABLE DATA " in line)
    if tables == 0:
        sys.exit("Backup verification failed: no table data found.")
    print(f"Backup verified: {tables} tables with data.")


def _restore(path: str) -> None:
    exe = shutil.which("pg_restore")
    if not exe:
        sys.exit("pg_restore not found. Install the PostgreSQL client tools.")
    _verify(path)
    answer = input("This REPLACES the current database contents. Type RESTORE to continue: ")
    if answer.strip() != "RESTORE":
        sys.exit("Cancelled.")
    subprocess.run([exe, "--clean", "--if-exists", "--no-owner", "--no-privileges", "--single-transaction",  # noqa: S603  # nosec B603
                    f"--dbname={_plain_pg_url()}", path], check=True)
    print("Restore complete. Run: uv run alembic upgrade head")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="household-admin", description="Household Expense AI administration")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gen-secrets")
    sub.add_parser("bootstrap")
    sp = sub.add_parser("set-password")
    sp.add_argument("user_id")
    sp.add_argument("--temporary", action="store_true", help="force a password change at next sign-in")
    sub.add_parser("unlock").add_argument("user_id")
    sub.add_parser("backup")
    sub.add_parser("restore").add_argument("file")
    sub.add_parser("verify-backup").add_argument("file")
    sub.add_parser("check")
    args = parser.parse_args(argv)

    if args.cmd == "gen-secrets":
        print(f"SECRET_KEY={secrets.token_urlsafe(48)}")
        print(f"EMAIL_ENCRYPTION_KEY={crypto.generate_key()}")
        print("# Store these in .env and back up EMAIL_ENCRYPTION_KEY safely.")
    elif args.cmd == "bootstrap":
        asyncio.run(_bootstrap())
    elif args.cmd == "set-password":
        asyncio.run(_set_password(args.user_id.lower(), args.temporary))
    elif args.cmd == "unlock":
        asyncio.run(_unlock(args.user_id.lower()))
    elif args.cmd == "backup":
        _backup()
    elif args.cmd == "restore":
        _restore(args.file)
    elif args.cmd == "verify-backup":
        _verify(args.file)
    elif args.cmd == "check":
        asyncio.run(_check())


if __name__ == "__main__":
    main()
