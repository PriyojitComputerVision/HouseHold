"""Low-level cryptographic helpers: Argon2id hashing and random tokens."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import string

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from app.core.config import get_settings

# argon2-cffi's PasswordHasher uses Argon2id by default.
_hasher = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=4)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    if not password_hash:
        return False
    try:
        return _hasher.verify(password_hash, password)
    except VerifyMismatchError, VerificationError, InvalidHashError:
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def hash_token(token: str) -> str:
    """Deterministic keyed hash for refresh tokens / reset codes stored in the DB."""
    key = get_settings().secret_key.encode()
    return hmac.new(key, token.encode(), hashlib.sha256).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def generate_temporary_password(length: int = 14) -> str:
    alphabet = string.ascii_letters + string.digits
    symbols = "!@#$%*?"
    while True:
        pwd = [secrets.choice(alphabet) for _ in range(length - 2)]
        pwd += [secrets.choice(symbols), secrets.choice(string.digits)]
        secrets.SystemRandom().shuffle(pwd)
        candidate = "".join(pwd)
        if password_problems(candidate) == []:
            return candidate


COMMON_PASSWORDS = {
    "password", "password1", "password123", "12345678", "123456789", "1234567890", "qwertyuiop",
    "iloveyou", "admin123", "welcome123", "letmein123", "abc123456", "qwerty123",
}


def password_problems(password: str, *, user_id: str | None = None) -> list[str]:
    """Return a list of human-readable reasons why a password is too weak."""
    s = get_settings()
    problems: list[str] = []
    if len(password) < s.password_min_length:
        problems.append(f"Password must be at least {s.password_min_length} characters long.")
    if len(password) > 128:
        problems.append("Password must be at most 128 characters long.")
    classes = sum(bool(re.search(p, password)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^A-Za-z0-9]"))
    if classes < 3:
        problems.append("Use at least three of: lowercase letters, uppercase letters, numbers, symbols.")
    if password.lower() in COMMON_PASSWORDS:
        problems.append("This password is too common.")
    if user_id and user_id.lower() in password.lower():
        problems.append("Password must not contain your User ID.")
    return problems
