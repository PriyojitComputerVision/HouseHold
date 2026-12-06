"""Reusable FastAPI dependencies: database, authentication, authorization, cookies."""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.errors import Forbidden, Unauthorized
from app.core.security import new_token
from app.database.session import get_db
from app.models import User
from app.models.enums import UserStatus
from app.services import jwt_service, permission_service, rbac_service, session_service
from app.services.rbac_service import AuthContext

log = logging.getLogger("app.security")

ACCESS_COOKIE = "hc_access"
REFRESH_COOKIE = "hc_refresh"
CSRF_COOKIE = "hc_csrf"
REFRESH_PATH = "/api/v1/auth"

DB = Annotated[AsyncSession, Depends(get_db)]


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def user_agent(request: Request) -> str:
    return request.headers.get("user-agent", "")[:300]


def set_auth_cookies(response: Response, *, access: str, access_max_age: int, refresh: str | None,
                     remember: bool) -> None:
    s = get_settings()
    persistent = s.remember_me_days * 86400 if remember else None
    common = {"secure": s.secure_cookies, "samesite": s.cookie_samesite}
    response.set_cookie(ACCESS_COOKIE, access, max_age=access_max_age if remember else None, httponly=True,
                        path="/", **common)
    if refresh is not None:
        response.set_cookie(REFRESH_COOKIE, refresh, max_age=persistent, httponly=True, path=REFRESH_PATH, **common)
        # CSRF double-submit token: readable by our JS, must be echoed in X-CSRF-Token.
        response.set_cookie(CSRF_COOKIE, new_token(24), max_age=persistent, httponly=False, path="/", **common)


def clear_auth_cookies(response: Response) -> None:
    s = get_settings()
    for name, path in ((ACCESS_COOKIE, "/"), (REFRESH_COOKIE, REFRESH_PATH), (CSRF_COOKIE, "/")):
        response.delete_cookie(name, path=path, secure=s.secure_cookies, samesite=s.cookie_samesite)


def _token_from(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(ACCESS_COOKIE)


async def get_auth(request: Request, db: DB) -> AuthContext:
    """Authenticated user of any status (pending users may see their own status)."""
    token = _token_from(request)
    if not token:
        raise Unauthorized("Please sign in.", code="NOT_AUTHENTICATED")
    claims = jwt_service.decode_access_token(token)
    sess = await session_service.get_active(db, claims["sid"])
    if sess is None or str(sess.user_id) != claims["sub"]:
        raise Unauthorized("Your session has ended. Please sign in again.", code="SESSION_INVALID")
    user = await db.get(User, int(claims["sub"]))
    if user is None:
        raise Unauthorized("Account not found.", code="SESSION_INVALID")
    if user.status in (UserStatus.DISABLED, UserStatus.REJECTED):
        await session_service.revoke(db, sess, f"account_{user.status.lower()}")
        await db.commit()
        log.warning("Request from %s account %s blocked", user.status, user.user_id)
        raise Unauthorized("This account is no longer active.", code="ACCOUNT_INACTIVE")
    perms = await permission_service.effective_permissions(db, user)
    ctx = AuthContext(user=user, session=sess, permissions=perms)
    request.state.user_id = user.user_id
    return ctx


Auth = Annotated[AuthContext, Depends(get_auth)]


async def get_active(ctx: Auth) -> AuthContext:
    """Approved, active user with a household and no pending forced password change.
    Required by every household financial endpoint."""
    if ctx.user.status == UserStatus.PENDING:
        raise Forbidden("Your account is waiting for administrator approval.", code="ACCOUNT_PENDING")
    if ctx.user.status != UserStatus.ACTIVE:
        raise Forbidden("This account is not active.", code="ACCOUNT_INACTIVE")
    if ctx.user.must_change_password:
        raise Forbidden("Please change your temporary password to continue.", code="PASSWORD_CHANGE_REQUIRED")
    if ctx.household_id is None:
        raise Forbidden("Your account is not assigned to a household yet.", code="NO_HOUSEHOLD")
    return ctx


Active = Annotated[AuthContext, Depends(get_active)]


def require_permission(perm: str):
    async def dep(ctx: Active) -> AuthContext:
        rbac_service.require_permission(ctx, perm)
        return ctx
    return Depends(dep)


async def get_super_admin(ctx: Active) -> AuthContext:
    if not ctx.is_super_admin:
        raise Forbidden("Only the Super Admin can do this.")
    return ctx


SuperAdmin = Annotated[AuthContext, Depends(get_super_admin)]
