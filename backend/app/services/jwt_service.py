"""Application JWTs (access tokens). Distinct from Google ID tokens, which are only
verified at login and never used to authorise API calls."""

from __future__ import annotations

from datetime import timedelta

import jwt

from app.core.config import get_settings
from app.core.errors import Unauthorized
from app.core.timeutils import utcnow

ISSUER = "household-expense-ai"
AUDIENCE = "household-expense-ai/api"


def create_access_token(user_id: int, session_id: str, token_version: int = 0) -> tuple[str, int]:
    s = get_settings()
    now = utcnow()
    exp = now + timedelta(minutes=s.access_token_minutes)
    claims = {
        "sub": str(user_id),
        "sid": session_id,
        "typ": "access",
        "ver": token_version,
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": int(now.timestamp()),
        "exp": int(exp.timestamp()),
    }
    return jwt.encode(claims, s.secret_key, algorithm=s.jwt_algorithm), s.access_token_minutes * 60


def decode_access_token(token: str) -> dict:
    s = get_settings()
    try:
        claims = jwt.decode(token, s.secret_key, algorithms=[s.jwt_algorithm], audience=AUDIENCE,
                            issuer=ISSUER, options={"require": ["exp", "iat", "sub", "sid", "typ"]})
    except jwt.ExpiredSignatureError:
        raise Unauthorized("Your session has expired.", code="TOKEN_EXPIRED")
    except jwt.InvalidTokenError:
        raise Unauthorized("Invalid authentication token.", code="TOKEN_INVALID")
    if claims.get("typ") != "access":
        raise Unauthorized("Invalid authentication token.", code="TOKEN_INVALID")
    return claims
