"""Authentication endpoints. Public: register, login, google, refresh, logout,
forgot/reset password. Everything else is guarded (RBAC + ABAC)."""

from __future__ import annotations

from fastapi import APIRouter, Request, Response

from app.api.deps import (
    DB,
    REFRESH_COOKIE,
    clear_auth_cookies,
    client_ip,
    set_auth_cookies,
    user_agent,
)
from app.api.guards import ANY_SIGNED_IN, guard
from app.api.v1.serializers import me_out, session_out, user_out
from app.core.errors import Unauthorized
from app.models import User
from app.schemas.auth import (
    ChangePasswordIn,
    ForgotPasswordIn,
    GoogleLoginIn,
    LoginIn,
    ProfileUpdateIn,
    RegisterIn,
    ResetPasswordIn,
)
from app.services import (
    audit_service,
    auth_service,
    jwt_service,
    permission_service,
    session_service,
    user_service,
)
from app.services.rbac_service import AuthContext

router = APIRouter(prefix="/auth", tags=["auth"])

SelfAny = guard("profile", "view", roles=ANY_SIGNED_IN, allow_pending=True, allow_password_change=True)


async def _issue(response: Response, db, result: auth_service.LoginResult) -> dict:
    access, max_age = jwt_service.create_access_token(result.user.id, result.session.id)
    set_auth_cookies(response, access=access, access_max_age=max_age, refresh=result.refresh_token,
                     remember=result.session.remember_me)
    perms = await permission_service.effective_permissions(db, result.user)
    ctx = AuthContext(user=result.user, session=result.session, permissions=perms)
    return {"user": me_out(ctx), "next": _next_page(result.user)}


def _next_page(user: User) -> str:
    if user.status == "PENDING":
        return "/pending.html"
    if user.must_change_password:
        return "/profile.html?force=1"
    return "/dashboard.html"


@router.post("/register", status_code=201)
async def register(body: RegisterIn, request: Request, db: DB):
    user = await auth_service.register(db, user_id=body.user_id, full_name=body.full_name, email=body.email,
                                       password=body.password, confirm_password=body.confirm_password,
                                       date_of_birth=body.date_of_birth, ip=client_ip(request))
    return {"message": "Registration received. An administrator must approve your account before you can use it.",
            "user": user_out(user)}


@router.post("/login")
async def login(body: LoginIn, request: Request, response: Response, db: DB):
    result = await auth_service.login(db, identifier=body.identifier, password=body.password,
                                      remember_me=body.remember_me, user_agent=user_agent(request), ip=client_ip(request))
    return await _issue(response, db, result)


@router.post("/google")
async def google(body: GoogleLoginIn, request: Request, response: Response, db: DB):
    result = await auth_service.google_login(db, credential=body.credential, remember_me=body.remember_me,
                                             user_agent=user_agent(request), ip=client_ip(request))
    return await _issue(response, db, result)


@router.post("/neon")
async def neon_login(body: GoogleLoginIn, request: Request, response: Response, db: DB):
    """Sign in with a Neon Auth (Better Auth) JWT obtained by the browser from NEON_AUTH_URL/token."""
    result = await auth_service.neon_auth_login(db, token=body.credential, remember_me=body.remember_me,
                                                user_agent=user_agent(request), ip=client_ip(request))
    return await _issue(response, db, result)


@router.post("/refresh")
async def refresh(request: Request, response: Response, db: DB):
    """Rotate the refresh token (HttpOnly cookie) and issue a new access token."""
    token = request.cookies.get(REFRESH_COOKIE, "")
    try:
        sess, new_refresh = await session_service.rotate(db, token)
    except Unauthorized:
        await db.commit()
        clear_auth_cookies(response)
        raise
    user = await db.get(User, sess.user_id)
    try:
        if user is None:
            raise Unauthorized("Account not found.", code="SESSION_INVALID")
        auth_service.check_account_usable(user)
    except Exception:
        await session_service.revoke(db, sess, "account_inactive")
        await db.commit()
        clear_auth_cookies(response)
        raise
    await db.commit()
    access, max_age = jwt_service.create_access_token(user.id, sess.id)
    set_auth_cookies(response, access=access, access_max_age=max_age, refresh=new_refresh, remember=sess.remember_me)
    return {"ok": True, "expires_in": max_age, "next": _next_page(user)}


@router.post("/logout")
async def logout(request: Request, response: Response, db: DB):
    """Log out of this browser (revokes this session). Works even with an expired access token."""
    token = request.cookies.get(REFRESH_COOKIE)
    if token:
        from sqlalchemy import select

        from app.core.security import hash_token
        from app.models import UserSession

        sess = await db.scalar(select(UserSession).where(UserSession.refresh_token_hash == hash_token(token)))
        if sess:
            await session_service.revoke(db, sess, "logout")
            audit_service.log(db, "auth.logout", household_id=None, entity_type="session", entity_id=sess.id,
                              ip=client_ip(request), details={"user_pk": sess.user_id})
            await db.commit()
    clear_auth_cookies(response)
    return {"message": "Signed out."}


@router.post("/logout-all")
async def logout_all(request: Request, response: Response, db: DB, ctx: AuthContext = SelfAny):
    count = await session_service.revoke_all(db, ctx.user.id, "logout_all")
    audit_service.log(db, "auth.logout_all", actor=ctx.user, details={"sessions": count}, ip=client_ip(request))
    await db.commit()
    clear_auth_cookies(response)
    return {"message": f"Signed out from {count} device(s)."}


@router.get("/me")
async def me(ctx: AuthContext = SelfAny):
    return me_out(ctx)


@router.patch("/me")
async def update_me(body: ProfileUpdateIn, request: Request, db: DB,
                    ctx: AuthContext = guard("profile", "edit", roles=ANY_SIGNED_IN, allow_password_change=True)):
    user = await user_service.update_profile(db, ctx, ctx.user, full_name=body.full_name, phone=body.phone,
                                             whatsapp=body.whatsapp,
                                             whatsapp_same_as_phone=body.whatsapp_same_as_phone,
                                             date_of_birth=body.date_of_birth, ip=client_ip(request))
    ctx.user = user
    return me_out(ctx)


@router.post("/me/emails/{email_id}/primary")
async def my_primary_email(email_id: int, request: Request, db: DB,
                           ctx: AuthContext = guard("profile", "edit", roles=ANY_SIGNED_IN)):
    user = await user_service.set_primary_email(db, ctx.user, ctx.user, email_id, client_ip(request))
    ctx.user = user
    return me_out(ctx)


@router.post("/change-password")
async def change_password(body: ChangePasswordIn, request: Request, db: DB,
                          ctx: AuthContext = guard("profile", "edit", roles=ANY_SIGNED_IN, allow_password_change=True)):
    await auth_service.change_password(db, ctx.user, ctx.session.id if ctx.session else None,
                                       current_password=body.current_password, new_password=body.new_password,
                                       confirm_password=body.confirm_password, ip=client_ip(request))
    return {"message": "Password changed. Other devices have been signed out."}


@router.post("/forgot-password", status_code=202)
async def forgot_password(body: ForgotPasswordIn, request: Request, db: DB):
    await auth_service.request_password_reset(db, body.identifier, client_ip(request))
    return {"message": "If the account exists, an administrator has been notified. They will give you a reset code "
                       "or a temporary password in person."}


@router.post("/reset-password")
async def reset_password(body: ResetPasswordIn, request: Request, db: DB):
    await auth_service.reset_password_with_code(db, identifier=body.identifier, code=body.code,
                                                new_password=body.new_password,
                                                confirm_password=body.confirm_password, ip=client_ip(request))
    return {"message": "Your password has been reset. Please sign in."}


# ------------------------------------------------------------------ own sessions
sessions_router = APIRouter(prefix="/sessions", tags=["sessions"])
OwnSessions = guard("session", "manage_own", roles=ANY_SIGNED_IN, allow_pending=True, allow_password_change=True)


@sessions_router.get("")
async def my_sessions(db: DB, ctx: AuthContext = OwnSessions):
    rows = await session_service.list_sessions(db, ctx.user.id)
    return [session_out(s, ctx.session.id if ctx.session else None) for s in rows]


@sessions_router.delete("/{session_id}")
async def revoke_my_session(session_id: str, request: Request, response: Response, db: DB,
                            ctx: AuthContext = OwnSessions):
    from app.core.errors import NotFound
    from app.models import UserSession

    sess = await db.get(UserSession, session_id)
    if sess is None or sess.user_id != ctx.user.id:
        raise NotFound("Session not found.")
    await session_service.revoke(db, sess, "revoked_by_user")
    audit_service.log(db, "session.revoke", actor=ctx.user, entity_type="session", entity_id=session_id,
                      ip=client_ip(request))
    await db.commit()
    if ctx.session and ctx.session.id == session_id:
        clear_auth_cookies(response)
    return {"message": "Session revoked."}
