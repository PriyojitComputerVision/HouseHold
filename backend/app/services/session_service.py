"""Server-side sessions with rotating, hashed refresh tokens.

* A session represents one browser profile (identified only by its HttpOnly cookie).
* Refresh tokens are random, stored as keyed hashes, and rotated on every use.
* Presenting an old (already rotated) refresh token outside a short grace window
  is treated as token theft and revokes the session.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Unauthorized
from app.core.security import hash_token, new_token
from app.core.timeutils import utcnow
from app.models import UserSession

ROTATION_GRACE_SECONDS = 30
log = logging.getLogger("app.security")


def describe_device(user_agent: str) -> str:
    ua = user_agent.lower()
    browser = next((b for k, b in (("edg/", "Edge"), ("opr/", "Opera"), ("chrome/", "Chrome"),
                                   ("firefox/", "Firefox"), ("safari/", "Safari")) if k in ua), "Browser")
    os_name = next((o for k, o in (("android", "Android"), ("iphone", "iPhone"), ("ipad", "iPad"),
                                   ("windows", "Windows"), ("mac os", "macOS"), ("linux", "Linux")) if k in ua), "")
    return f"{browser} on {os_name}".strip() if os_name else browser


def _expiry(remember_me: bool, now: datetime) -> datetime:
    s = get_settings()
    return now + (timedelta(days=s.remember_me_days) if remember_me else timedelta(hours=s.session_hours))


async def create_session(db: AsyncSession, user_id: int, *, remember_me: bool, user_agent: str, ip: str,
                   auth_method: str) -> tuple[UserSession, str]:
    now = utcnow()
    token = new_token()
    sess = UserSession(
        id=uuid.uuid4().hex, user_id=user_id, refresh_token_hash=hash_token(token), remember_me=remember_me,
        auth_method=auth_method, user_agent=(user_agent or "")[:300], ip_address=(ip or "")[:64],
        device_label=describe_device(user_agent or ""), created_at=now, last_used_at=now,
        expires_at=_expiry(remember_me, now),
    )
    db.add(sess)
    await db.flush()
    return sess, token


def is_active(sess: UserSession | None) -> bool:
    return bool(sess) and sess.revoked_at is None and sess.expires_at > utcnow()


async def get_active(db: AsyncSession, session_id: str) -> UserSession | None:
    sess = await db.get(UserSession, session_id)
    return sess if is_active(sess) else None


async def rotate(db: AsyncSession, refresh_token: str) -> tuple[UserSession, str | None]:
    """Validate a refresh token and rotate it. Returns (session, new_token or None).

    new_token is None when a concurrent request already rotated the token within the
    grace window; the browser already holds the newer cookie in that case.
    """
    if not refresh_token:
        raise Unauthorized("Please sign in.", code="NO_SESSION")
    h = hash_token(refresh_token)
    now = utcnow()
    sess = await db.scalar(select(UserSession).where(UserSession.refresh_token_hash == h))
    if sess is None:
        old = await db.scalar(select(UserSession).where(UserSession.previous_token_hash == h))
        if old is not None and is_active(old) and (now - old.last_used_at).total_seconds() <= ROTATION_GRACE_SECONDS:
            return old, None
        if old is not None and old.revoked_at is None:
            old.revoked_at = now
            old.revoked_reason = "refresh_token_reuse"
            log.warning("Refresh token reuse detected; session %s revoked (user id %s)", old.id, old.user_id)
            await db.flush()
        raise Unauthorized("Your session is no longer valid. Please sign in again.", code="SESSION_INVALID")
    if not is_active(sess):
        raise Unauthorized("Your session has expired. Please sign in again.", code="SESSION_EXPIRED")
    token = new_token()
    sess.previous_token_hash = sess.refresh_token_hash
    sess.refresh_token_hash = hash_token(token)
    sess.last_used_at = now
    sess.rotation_count += 1
    if sess.remember_me:  # sliding window for persistent sessions
        sess.expires_at = _expiry(True, now)
    await db.flush()
    return sess, token


async def revoke(db: AsyncSession, sess: UserSession, reason: str) -> None:
    if sess.revoked_at is None:
        sess.revoked_at = utcnow()
        sess.revoked_reason = reason
        await db.flush()


async def revoke_all(db: AsyncSession, user_id: int, reason: str, *, except_session_id: str | None = None) -> int:
    stmt = (update(UserSession).where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=utcnow(), revoked_reason=reason))
    if except_session_id:
        stmt = stmt.where(UserSession.id != except_session_id)
    res = await db.execute(stmt)
    return res.rowcount or 0


async def list_sessions(db: AsyncSession, user_id: int, include_inactive: bool = False) -> list[UserSession]:
    rows = list(await db.scalars(select(UserSession).where(UserSession.user_id == user_id)
                                 .order_by(UserSession.last_used_at.desc())))
    return rows if include_inactive else [s for s in rows if is_active(s)]
