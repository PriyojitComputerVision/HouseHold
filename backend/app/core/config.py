"""Application configuration loaded from environment variables / .env files."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent


def _is_origin(value: str) -> bool:
    """True for a bare web origin: http(s)://host[:port] with nothing else."""
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(value)
        _ = parts.port  # raises ValueError for a bad port
    except ValueError:
        return False
    return (parts.scheme in ("http", "https") and bool(parts.hostname) and "*" not in value
            and not parts.username and not parts.password and parts.path == "" and not parts.query
            and not parts.fragment)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(PROJECT_ROOT / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Household Expense AI"
    environment: str = Field(default="development", description="development | production | test")
    debug: bool = False
    log_level: str = "WARNING"  # warnings and errors only by default

    # Time zone used for "today", current month, recurring schedules, etc.
    app_timezone: str = "Asia/Kolkata"
    default_currency: str = "INR"

    # PostgreSQL is the single source of truth.
    database_url: str = "postgresql+asyncpg://housecost:housecost@localhost:5432/housecost"
    # Verify the database server's TLS certificate and hostname when SSL is used.
    database_ssl_verify: bool = True
    # Local folder for logs/backups (and receipts/models when STORAGE_BACKEND=local).
    storage_dir: Path = PROJECT_ROOT / "storage"
    # Object storage for receipts + model artifacts: "local" or "s3" (any S3-compatible service).
    storage_backend: str = "local"
    s3_bucket: str | None = None
    s3_prefix: str = "housecost"
    aws_endpoint_url_s3: str | None = None
    aws_access_key_id: str | None = None
    aws_secret_access_key: str | None = None
    aws_region: str | None = None
    frontend_dir: Path = PROJECT_ROOT / "frontend"

    # Security
    secret_key: str = Field(default="CHANGE-ME-dev-only-secret-key-please-change-0000000000")
    # AES-256-GCM key for encrypting email addresses at rest (base64, 32 bytes).
    email_encryption_key: str | None = None
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = 15
    session_hours: int = 12  # normal login (no Remember Me)
    remember_me_days: int = 30
    cookie_secure: bool = False  # forced True when HTTPS is enabled
    # HTTPS served directly by uvicorn (optional; Caddy/Nginx can terminate TLS instead).
    ssl_certfile: Path | None = None
    ssl_keyfile: Path | None = None
    force_https: bool = False  # redirect http:// to https:// (use behind a TLS proxy or with SSL_CERTFILE)
    cookie_samesite: str = "lax"
    # Extra origins (scheme://host[:port]) allowed to call the API cross-origin with cookies. Normally empty:
    # the front end is served by this app, so every call is same-origin. "*" is refused (credentials).
    cors_origins: list[str] = Field(default_factory=list)
    trusted_hosts: list[str] = Field(default_factory=lambda: ["*"])

    login_max_failures: int = 5
    login_lockout_minutes: int = 15
    auth_rate_limit_per_minute: int = 20
    password_min_length: int = 10

    # Bootstrap super admin
    super_admin_email: str | None = None
    super_admin_user_id: str | None = None
    super_admin_full_name: str = "Super Admin"
    super_admin_initial_password: str | None = None  # optional, used once if the account has no password
    host: str = "0.0.0.0"  # noqa: S104  # nosec B104 - bind address for the bundled server (put a proxy/firewall in front)
    port: int = 8000
    # Proxies whose X-Forwarded-For / X-Forwarded-Proto headers are trusted ("*" on Render, Railway etc.).
    forwarded_allow_ips: str = "127.0.0.1"
    default_household_name: str = "My Household"
    # Public address of the site (e.g. https://household.example.com), used for absolute URLs in
    # sitemap.xml, robots.txt and security.txt. When empty the request's own address is used.
    public_base_url: str | None = None
    # security.txt (RFC 9116): where to report vulnerabilities, and the disclosure policy.
    security_contact: str = "https://github.com/PriyojitComputerVision/HouseHold/security/advisories/new"
    security_policy_url: str = "https://github.com/PriyojitComputerVision/HouseHold/blob/main/SECURITY.md"

    # Google OAuth (optional)
    google_client_id: str | None = None

    # Neon Auth / Better Auth (optional extra sign-in; JWT verified with JWKS)
    neon_auth_url: str | None = None
    neon_auth_jwks_url: str | None = None

    # Google Sheets (optional) - service account JSON key file path
    google_service_account_file: Path | None = None

    # Receipts
    max_receipt_mb: int = 8

    # Background worker
    worker_enabled: bool = True
    worker_poll_seconds: float = 5.0

    # Google Sheets quota protection (Google allows 60 requests a minute per user)
    sheets_min_request_interval_seconds: float = 1.2   # pacing between API requests (at most 50 a minute)
    sheets_batch_window_seconds: float = 15.0          # wait for a burst of edits to finish, then sync once
    sheets_retry_attempts: int = 5                     # tenacity retries on 429 / 5xx / network errors

    @field_validator("ssl_certfile", "ssl_keyfile", "google_service_account_file", "google_client_id",
                     "neon_auth_url", "neon_auth_jwks_url", "s3_bucket", "aws_endpoint_url_s3", "aws_access_key_id",
                     "aws_secret_access_key", "aws_region", "email_encryption_key", "super_admin_email",
                     "super_admin_user_id", "super_admin_initial_password", "public_base_url", mode="before")
    @classmethod
    def _empty_is_none(cls, v):
        """An empty value in .env means 'not configured' (never Path('.') or '')."""
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("cors_origins", "trusted_hosts", mode="before")
    @classmethod
    def _split_csv(cls, v):
        if isinstance(v, str):
            return [s.strip() for s in v.split(",") if s.strip()]
        return v

    @field_validator("cors_origins")
    @classmethod
    def _valid_origins(cls, v: list[str]) -> list[str]:
        out = []
        for origin in v:
            origin = origin.rstrip("/")
            if not _is_origin(origin):
                raise ValueError(f"CORS_ORIGINS entries must be plain origins like https://app.example.com "
                                 f"(no '*', path, query or credentials): {origin!r}")
            out.append(origin.lower())
        return out

    @field_validator("public_base_url")
    @classmethod
    def _valid_base_url(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.rstrip("/")
        if not _is_origin(v):
            raise ValueError("PUBLIC_BASE_URL must look like https://household.example.com (no path)")
        return v

    @property
    def receipts_dir(self) -> Path:
        return self.storage_dir / "receipts"

    @property
    def models_dir(self) -> Path:
        return self.storage_dir / "models"

    @property
    def backups_dir(self) -> Path:
        return self.storage_dir / "backups"

    @property
    def https_enabled(self) -> bool:
        return bool(self.ssl_certfile and self.ssl_keyfile) or self.force_https

    @property
    def secure_cookies(self) -> bool:
        return self.cookie_secure or self.https_enabled or self.is_production

    @property
    def google_oauth_enabled(self) -> bool:
        return bool(self.google_client_id)

    @property
    def neon_auth_enabled(self) -> bool:
        return bool(self.neon_auth_url and self.neon_auth_jwks_url)

    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    def ensure_dirs(self) -> None:
        for d in (self.receipts_dir, self.models_dir, self.backups_dir, self.storage_dir / "logs"):
            d.mkdir(parents=True, exist_ok=True)

    def validate_for_production(self) -> None:
        if self.is_production:
            if self.secret_key.startswith("CHANGE-ME") or len(self.secret_key) < 32:
                raise RuntimeError("SECRET_KEY must be set to a strong random value (>= 32 chars) in production")


@lru_cache
def get_settings() -> Settings:
    return Settings()
