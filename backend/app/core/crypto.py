"""Field-level encryption for personal data (email addresses).

* Encryption: AES-256-GCM (authenticated) with a random 96-bit nonce per value.
  Stored format: "v1:" + base64(nonce || ciphertext+tag).
* Lookups: a keyed HMAC-SHA256 "blind index" of the normalised email allows exact
  matching and uniqueness without storing the plaintext.
* Keys: EMAIL_ENCRYPTION_KEY (base64, 32 bytes). Two sub-keys are derived with HKDF
  (one for encryption, one for the blind index). In development, if the key is not
  set, a key is derived from SECRET_KEY with a warning; production requires it.

Losing EMAIL_ENCRYPTION_KEY makes stored emails unrecoverable - back it up.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import os
from functools import lru_cache

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import get_settings

log = logging.getLogger("app.security")
VERSION = "v1"
AAD = b"household-expense-ai:email"


class DecryptionError(Exception):
    pass


def generate_key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


@lru_cache
def _keys() -> tuple[bytes, bytes]:
    s = get_settings()
    if s.email_encryption_key:
        try:
            master = base64.urlsafe_b64decode(s.email_encryption_key.encode() + b"==")
        except ValueError as exc:
            raise RuntimeError("EMAIL_ENCRYPTION_KEY must be base64 (generate one with the CLI: gen-key)") from exc
        if len(master) < 32:
            raise RuntimeError("EMAIL_ENCRYPTION_KEY must decode to at least 32 bytes")
    else:
        if s.is_production:
            raise RuntimeError("EMAIL_ENCRYPTION_KEY must be set in production")
        log.warning("EMAIL_ENCRYPTION_KEY is not set; deriving a development key from SECRET_KEY")
        master = hashlib.sha256(("dev-email-key:" + s.secret_key).encode()).digest()

    def derive(info: bytes) -> bytes:
        return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(master)

    return derive(b"email-encryption"), derive(b"email-blind-index")


def reset_key_cache() -> None:
    _keys.cache_clear()


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _aad(context: str | None) -> bytes:
    # Optional context binds a ciphertext to its owner record (it cannot be copied elsewhere).
    return AAD if not context else AAD + b"|" + context.encode("utf-8")


def encrypt(plaintext: str, aad: str | None = None) -> str:
    key, _ = _keys()
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), _aad(aad))
    return f"{VERSION}:" + base64.urlsafe_b64encode(nonce + ct).decode()


def decrypt(token: str, aad: str | None = None) -> str:
    key, _ = _keys()
    try:
        version, payload = token.split(":", 1)
        if version != VERSION:
            raise DecryptionError(f"Unsupported ciphertext version {version}")
        raw = base64.urlsafe_b64decode(payload.encode())
        return AESGCM(key).decrypt(raw[:12], raw[12:], _aad(aad)).decode("utf-8")
    except DecryptionError:
        raise
    except Exception as exc:
        log.error("Decryption failed (wrong EMAIL_ENCRYPTION_KEY, wrong context or corrupted data)")
        raise DecryptionError("Could not decrypt value") from exc


def blind_index(email: str) -> str:
    _, key = _keys()
    return hmac.new(key, normalize_email(email).encode("utf-8"), hashlib.sha256).hexdigest()


def mask_email(email: str | None) -> str | None:
    """j•••@gmail.com - for logs, audit details and notifications."""
    if not email or "@" not in email:
        return email
    local, domain = email.split("@", 1)
    return f"{local[:1]}•••@{domain}"
