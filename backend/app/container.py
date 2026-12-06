"""Container start-up helpers used by ``household`` when HOUSEHOLD_DATA_DIR is set (the Docker image).

* SECRET_KEY / EMAIL_ENCRYPTION_KEY are generated once and kept in ``<data>/secrets`` unless
  they are provided as environment variables. Losing EMAIL_ENCRYPTION_KEY makes stored e-mail
  addresses unreadable, so back up the data volume.
* Without DATABASE_URL, a private PostgreSQL server is started from ``<data>/postgres``
  (listening on 127.0.0.1 only) and stopped again when the app exits.

Everything runs as the same unprivileged user; no shell scripts are involved.
"""

from __future__ import annotations

import atexit
import base64
import os
import secrets
import shutil
import subprocess  # nosec B404 - fixed PostgreSQL binaries, no shell, no user input
import time
from pathlib import Path

PG_BIN = Path(os.environ.get("HOUSEHOLD_PG_BIN", "/usr/lib/postgresql/17/bin"))
PG_PORT = 5432
DB_NAME = "housecost"


def _secret_file(path: Path, make) -> str:
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        path.write_text(make() + "\n", encoding="utf-8")
    path.chmod(0o600)
    return path.read_text(encoding="utf-8").strip()


def _run(*args: str, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), check=True, capture_output=True, text=True, **kw)  # noqa: S603  # nosec B603


def _start_postgres(data: Path, secret_dir: Path) -> str:
    pgdata = data / "postgres"
    password = _secret_file(secret_dir / "postgres_password", lambda: secrets.token_urlsafe(24))
    env = {**os.environ, "PGPASSWORD": password}
    if not (pgdata / "PG_VERSION").exists():
        print("First start: creating the built-in PostgreSQL database in", pgdata, flush=True)
        pgdata.mkdir(parents=True, exist_ok=True)
        pgdata.chmod(0o700)
        pwfile = secret_dir / ".initdb_pw"
        pwfile.write_text(password, encoding="utf-8")
        pwfile.chmod(0o600)
        try:
            _run(str(PG_BIN / "initdb"), "-D", str(pgdata), "-U", "postgres", f"--pwfile={pwfile}",
                 "-A", "scram-sha-256", "-E", "UTF8")
        finally:
            pwfile.unlink(missing_ok=True)
        with (pgdata / "postgresql.conf").open("a", encoding="utf-8") as f:
            f.write(f"\nlisten_addresses = '127.0.0.1'\nport = {PG_PORT}\nunix_socket_directories = '{pgdata}'\n")
    _run(str(PG_BIN / "pg_ctl"), "-D", str(pgdata), "-w", "-l", str(data / "postgres.log"), "start")
    atexit.register(lambda: subprocess.run(  # noqa: S603  # nosec B603
        [str(PG_BIN / "pg_ctl"), "-D", str(pgdata), "-m", "fast", "stop"], capture_output=True, check=False))

    psql = [str(PG_BIN / "psql"), "-h", "127.0.0.1", "-p", str(PG_PORT), "-U", "postgres", "-tA", "-c"]
    for _ in range(30):
        try:
            q = f"SELECT 1 FROM pg_database WHERE datname = '{DB_NAME}'"  # noqa: S608  # nosec B608 - constant
            found = _run(*psql, q, env=env).stdout.strip()
            break
        except subprocess.CalledProcessError:
            time.sleep(1)
    else:
        raise RuntimeError(f"Built-in PostgreSQL did not start; see {data / 'postgres.log'}")
    if found != "1":
        _run(*psql, f"CREATE DATABASE {DB_NAME}", env=env)
    print("Using the built-in PostgreSQL database.", flush=True)
    return f"postgresql://postgres:{password}@127.0.0.1:{PG_PORT}/{DB_NAME}"


def prepare() -> None:
    """Set up keys and the database in the data volume. Must run before settings are loaded."""
    raw = os.environ.get("HOUSEHOLD_DATA_DIR")
    if not raw:
        return
    data = Path(raw)
    secret_dir = data / "secrets"
    secret_dir.mkdir(parents=True, exist_ok=True)
    secret_dir.chmod(0o700)
    (data / "storage").mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("STORAGE_DIR", str(data / "storage"))

    for name in ("SECRET_KEY", "EMAIL_ENCRYPTION_KEY"):
        if not os.environ.get(name):
            os.environ[name] = _secret_file(secret_dir / name,
                                            lambda: base64.b64encode(secrets.token_bytes(32)).decode())

    if not os.environ.get("DATABASE_URL"):
        if not shutil.which("initdb", path=str(PG_BIN)):
            raise RuntimeError("DATABASE_URL is not set and no built-in PostgreSQL is available")
        os.environ["DATABASE_URL"] = _start_postgres(data, secret_dir)
        os.environ["DATABASE_SSL_VERIFY"] = "false"
