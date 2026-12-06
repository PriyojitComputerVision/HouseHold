"""Authentication: registration, password login, Google login, password changes
and the administrator-assisted password reset flow."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto, security
from app.core.config import get_settings
from app.core.errors import AppError, Conflict, Forbidden, Unauthorized, ValidationFailed
from app.core.timeutils import ensure_utc, today, utcnow
from app.models import LoginAttempt, PasswordReset, User, UserEmail, UserSession
from app.models.enums import RoleCode, UserStatus
from app.repositories import user_repository as users
from app.services import audit_service, notification_service, session_service
from app.services.bootstrap_service import assign_role

log = logging.getLogger("app.security")

USER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,39}$")
NAME_RE = re.compile(r"^[^<>{}\[\]\\/`$;=]{2,120}$")
_DUMMY_HASH: str | None = None


async def hash_password(password: str) -> str:
    return await asyncio.to_thread(security.hash_password, password)


async def verify_password(password_hash: str | None, password: str) -> bool:
    global _DUMMY_HASH
    if not password_hash:
        # Spend comparable time when the account has no password, to avoid user enumeration by timing.
        if _DUMMY_HASH is None:
            _DUMMY_HASH = await hash_password(security.new_token(12))
        await asyncio.to_thread(security.verify_password, _DUMMY_HASH, password)
        return False
    return await asyncio.to_thread(security.verify_password, password_hash, password)


def validate_user_id(user_id: str) -> str:
    uid = user_id.strip().lower()
    if not USER_ID_RE.match(uid):
        raise ValidationFailed("User ID must be 3-40 characters: letters, numbers, dot, dash or underscore, "
                               "starting with a letter or number.", details=[{"field": "user_id"}])
    return uid


def validate_full_name(name: str) -> str:
    name = " ".join(name.split())
    if not NAME_RE.match(name):
        raise ValidationFailed("Please enter a valid full name (2-120 characters, no special symbols).",
                               details=[{"field": "full_name"}])
    return name


def validate_date_of_birth(dob: date) -> date:
    t = today()
    if dob > t:
        raise ValidationFailed("Date of birth cannot be in the future.", details=[{"field": "date_of_birth"}])
    if dob.year < t.year - 120:
        raise ValidationFailed("Please check the date of birth (more than 120 years ago).",
                               details=[{"field": "date_of_birth"}])
    return dob


def validate_new_password(password: str, confirm: str | None, user_id: str | None) -> None:
    if confirm is not None and password != confirm:
        raise ValidationFailed("The passwords do not match.", details=[{"field": "confirm_password"}])
    problems = security.password_problems(password, user_id=user_id)
    if problems:
        raise ValidationFailed(problems[0], code="WEAK_PASSWORD", details=[{"field": "password", "message": p}
                                                                         for p in problems])


async def _ensure_email_free(db: AsyncSession, email: str) -> str:
    email = users.normalize_email(email)
    if await users.email_owner(db, email) is not None:
        raise Conflict("This email address is already registered.", code="EMAIL_TAKEN",
                       details=[{"field": "email"}])
    return email


@dataclass
class LoginResult:
    user: User
    session: UserSession
    refresh_token: str


# ------------------------------------------------------------------ registration
async def register(db: AsyncSession, *, user_id: str, full_name: str, email: str, password: str,
                   confirm_password: str, date_of_birth: date, ip: str) -> User:
    uid = validate_user_id(user_id)
    name = validate_full_name(full_name)
    dob = validate_date_of_birth(date_of_birth)
    if await users.by_login_id(db, uid):
        raise Conflict("This User ID is already taken. Please choose another.", code="USER_ID_TAKEN",
                       details=[{"field": "user_id"}])
    email_n = await _ensure_email_free(db, email)
    validate_new_password(password, confirm_password, uid)
    user = User(user_id=uid, full_name=name, password_hash=await hash_password(password), date_of_birth=dob,
                status=UserStatus.PENDING, auth_provider="password", password_changed_at=utcnow())
    db.add(user)
    await db.flush()
    db.add(UserEmail(user_id=user.id, email=email_n, is_primary=True, verified=False, added_at=utcnow()))
    await db.flush()
    await assign_role(db, user, RoleCode.MEMBER)
    audit_service.log(db, "auth.register", actor=user, entity_type="user", entity_id=user.id,
                      details={"user_id": uid, "method": "password"}, ip=ip)
    await notification_service.notify_approvers(
        db, None, "user.pending", f"New registration: {name}",
        f"{name} ({uid}, {crypto.mask_email(email_n)}) registered and is waiting for approval.", link="/admin.html#users",
        dedupe_key=f"pending:{user.id}")
    await db.commit()
    return user


# ------------------------------------------------------------------ password login
async def _recent_failures(db: AsyncSession, identifier: str) -> int:
    since = utcnow() - timedelta(minutes=get_settings().login_lockout_minutes)
    rows = await db.scalars(select(LoginAttempt.success).where(
        LoginAttempt.identifier == attempt_identifier(identifier), LoginAttempt.attempted_at >= since)
        .order_by(LoginAttempt.attempted_at.desc()).limit(50))
    count = 0
    for ok in rows:
        if ok:
            break
        count += 1
    return count


def attempt_identifier(identifier: str) -> str:
    """Login-attempt key. Emails are never stored in plaintext: only their blind index."""
    ident = identifier.strip().lower()
    return f"email:{crypto.blind_index(ident)}" if "@" in ident else ident[:254]


def _record(db: AsyncSession, identifier: str, user: User | None, ip: str, success: bool, reason: str) -> None:
    db.add(LoginAttempt(identifier=attempt_identifier(identifier), user_id=user.id if user else None, ip_address=ip[:64],
                        success=success, reason=reason, attempted_at=utcnow()))


def check_account_usable(user: User) -> None:
    if user.status == UserStatus.DISABLED:
        raise Forbidden("This account has been disabled. Please contact the administrator.", code="ACCOUNT_DISABLED")
    if user.status == UserStatus.REJECTED:
        raise Forbidden("This registration was not approved. Please contact the administrator.",
                        code="ACCOUNT_REJECTED")


async def login(db: AsyncSession, *, identifier: str, password: str, remember_me: bool, user_agent: str,
                ip: str) -> LoginResult:
    s = get_settings()
    ident = identifier.strip().lower()
    user = await users.by_identifier(db, ident)
    generic = Unauthorized("Incorrect User ID/email or password.", code="INVALID_CREDENTIALS")

    if user and user.locked_until and ensure_utc(user.locked_until) > utcnow():
        _record(db, ident, user, ip, False, "locked")
        await db.commit()
        log.warning("Login blocked for locked account %s from %s", user.user_id, ip)
        raise AppError("Too many failed attempts. Please try again later.", code="ACCOUNT_LOCKED", status_code=429)

    ok = await verify_password(user.password_hash if user else None, password)
    if not ok:
        _record(db, ident, user, ip, False, "bad_password" if user else "unknown_user")
        if user:
            user.failed_login_count += 1
            if user.failed_login_count >= s.login_max_failures:
                user.locked_until = utcnow() + timedelta(minutes=s.login_lockout_minutes)
                user.failed_login_count = 0
                audit_service.log(db, "auth.lockout", actor=user, entity_type="user", entity_id=user.id, ip=ip)
                log.warning("Account %s locked after repeated failed logins (ip %s)", user.user_id, ip)
        await db.commit()
        log.warning("Failed login for '%s' from %s", crypto.mask_email(ident) if "@" in ident else ident, ip)
        raise generic

    check_account_usable(user)
    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = utcnow()
    if security.needs_rehash(user.password_hash):
        user.password_hash = await hash_password(password)
    sess, token = await session_service.create_session(db, user.id, remember_me=remember_me, user_agent=user_agent,
                                                       ip=ip, auth_method="password")
    _record(db, ident, user, ip, True, "ok")
    audit_service.log(db, "auth.login", actor=user, entity_type="session", entity_id=sess.id,
                      details={"method": "password", "remember_me": remember_me, "device": sess.device_label}, ip=ip)
    await db.commit()
    return LoginResult(user, sess, token)


# ------------------------------------------------------------------ Google login
def _verify_google_token_sync(credential: str, client_id: str) -> dict:
    from google.auth.transport import requests as g_requests
    from google.oauth2 import id_token

    # Verifies signature (Google certs), audience, expiry and issuer.
    return id_token.verify_oauth2_token(credential, g_requests.Request(), audience=client_id, clock_skew_in_seconds=10)


async def verify_google_credential(credential: str) -> dict:
    s = get_settings()
    if not s.google_client_id:
        raise AppError("Google sign-in is not configured on this server.", code="GOOGLE_DISABLED", status_code=503)
    try:
        info = await asyncio.to_thread(_verify_google_token_sync, credential, s.google_client_id)
    except ValueError as exc:
        log.warning("Google ID token rejected: %s", exc)
        raise Unauthorized("Google sign-in could not be verified. Please try again.", code="GOOGLE_TOKEN_INVALID")
    if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise Unauthorized("Google sign-in could not be verified.", code="GOOGLE_TOKEN_INVALID")
    if not info.get("email") or not info.get("email_verified"):
        raise Unauthorized("Your Google account email is not verified.", code="GOOGLE_EMAIL_UNVERIFIED")
    return info


async def google_login(db: AsyncSession, *, credential: str, remember_me: bool, user_agent: str,
                       ip: str) -> LoginResult:
    info = await verify_google_credential(credential)
    sub, email = info["sub"], users.normalize_email(info["email"])
    user = await db.scalar(select(User).where(User.google_sub == sub))
    if user is None:
        owner = await users.email_owner(db, email)
        if owner is not None:
            user = await users.get(db, owner.user_id)
            # Never let a self-registered, unapproved account capture a Google identity.
            if user.auth_provider == "password" and user.status != UserStatus.ACTIVE:
                raise Conflict("An account with this email is awaiting approval. Please sign in with your "
                               "User ID and password.", code="ACCOUNT_PENDING_PASSWORD")
            user.google_sub = sub
            owner.verified = True
            audit_service.log(db, "auth.google_linked", actor=user, entity_type="user", entity_id=user.id, ip=ip)
        else:
            login_id = await users.unique_login_id(db, email.split("@")[0])
            name = info.get("name") or email.split("@")[0]
            user = User(user_id=login_id, full_name=name[:120], google_sub=sub, status=UserStatus.PENDING,
                        auth_provider="google")
            db.add(user)
            await db.flush()
            db.add(UserEmail(user_id=user.id, email=email, is_primary=True, verified=True, added_at=utcnow()))
            await db.flush()
            await assign_role(db, user, RoleCode.MEMBER)
            audit_service.log(db, "auth.register", actor=user, entity_type="user", entity_id=user.id,
                              details={"user_id": login_id, "method": "google"}, ip=ip)
            await notification_service.notify_approvers(
                db, None, "user.pending", f"New registration: {user.full_name}",
                f"{user.full_name} ({crypto.mask_email(email)}) signed up with Google and is waiting for approval.",
                link="/admin.html#users", dedupe_key=f"pending:{user.id}")
    await users.reload(db, user)
    check_account_usable(user)
    user.last_login_at = utcnow()
    sess, token = await session_service.create_session(db, user.id, remember_me=remember_me, user_agent=user_agent,
                                                       ip=ip, auth_method="google")
    _record(db, email, user, ip, True, "google")
    audit_service.log(db, "auth.login", actor=user, entity_type="session", entity_id=sess.id,
                      details={"method": "google", "remember_me": remember_me, "device": sess.device_label}, ip=ip)
    await db.commit()
    return LoginResult(user, sess, token)


# ------------------------------------------------------------------ password management
async def change_password(db: AsyncSession, user: User, current_session_id: str | None, *, current_password: str,
                          new_password: str, confirm_password: str, ip: str) -> None:
    if user.password_hash:
        if not await verify_password(user.password_hash, current_password):
            log.warning("Password change with wrong current password for %s", user.user_id)
            raise ValidationFailed("Your current password is incorrect.", details=[{"field": "current_password"}])
        if await verify_password(user.password_hash, new_password):
            raise ValidationFailed("The new password must be different from the current one.")
    validate_new_password(new_password, confirm_password, user.user_id)
    was_temporary = user.must_change_password
    user.password_hash = await hash_password(new_password)  # old/temporary password is invalid from now on
    user.must_change_password = False
    user.password_changed_at = utcnow()
    revoked = await session_service.revoke_all(db, user.id, "password_changed", except_session_id=current_session_id)
    audit_service.log(db, "auth.password_changed", actor=user, entity_type="user", entity_id=user.id,
                      details={"was_temporary": was_temporary, "other_sessions_revoked": revoked}, ip=ip)
    await db.commit()


async def request_password_reset(db: AsyncSession, identifier: str, ip: str) -> None:
    """Admin-assisted recovery: records a request and notifies administrators.
    Always behaves the same way whether or not the account exists."""
    user = await users.by_identifier(db, identifier)
    if user is None or user.status != UserStatus.ACTIVE:
        log.warning("Password reset requested for unknown/inactive identifier from %s", ip)
        return
    open_req = await db.scalar(select(PasswordReset).where(PasswordReset.user_id == user.id,
                                                           PasswordReset.status == "REQUESTED"))
    if open_req is None:
        db.add(PasswordReset(user_id=user.id, status="REQUESTED", requested_at=utcnow()))
    audit_service.log(db, "auth.password_reset_requested", actor=user, entity_type="user", entity_id=user.id, ip=ip)
    await notification_service.notify_approvers(
        db, user.household_id, "password.reset_request", f"Password reset requested: {user.full_name}",
        f"{user.full_name} ({user.user_id}) forgot their password. Issue a reset code or temporary password "
        "from User Management and give it to them in person.", link="/admin.html#resets",
        dedupe_key=f"reset:{user.id}:{utcnow().date().isoformat()}")
    await db.commit()


async def reset_password_with_code(db: AsyncSession, *, identifier: str, code: str, new_password: str,
                                   confirm_password: str, ip: str) -> None:
    user = await users.by_identifier(db, identifier)
    invalid = ValidationFailed("The reset code is invalid or has expired.", code="RESET_CODE_INVALID")
    if user is None:
        raise invalid
    req = await db.scalar(select(PasswordReset).where(PasswordReset.user_id == user.id, PasswordReset.status == "ISSUED")
                          .order_by(PasswordReset.issued_at.desc()))
    if (req is None or not req.code_hash or not security.constant_time_equals(req.code_hash, security.hash_token(code.strip()))
            or (req.expires_at and ensure_utc(req.expires_at) < utcnow())):
        _record(db, identifier.lower(), user, ip, False, "bad_reset_code")
        await db.commit()
        log.warning("Invalid password reset code for %s from %s", user.user_id, ip)
        raise invalid
    validate_new_password(new_password, confirm_password, user.user_id)
    user.password_hash = await hash_password(new_password)
    user.must_change_password = False
    user.password_changed_at = utcnow()
    user.failed_login_count = 0
    user.locked_until = None
    req.status = "USED"
    req.used_at = utcnow()
    await session_service.revoke_all(db, user.id, "password_reset")
    audit_service.log(db, "auth.password_reset_completed", actor=user, entity_type="user", entity_id=user.id, ip=ip)
    await db.commit()


# ------------------------------------------------------------------ Neon Auth (Better Auth) login
_jwks_client = None


def _verify_neon_token_sync(token: str) -> dict:
    import jwt

    global _jwks_client
    s = get_settings()
    if _jwks_client is None:
        _jwks_client = jwt.PyJWKClient(s.neon_auth_jwks_url, cache_keys=True, lifespan=3600, timeout=10)
    key = _jwks_client.get_signing_key_from_jwt(token)
    from urllib.parse import urlsplit

    origin = "{0.scheme}://{0.netloc}".format(urlsplit(s.neon_auth_url))
    claims = jwt.decode(token, key.key, algorithms=["EdDSA", "ES256", "RS256"],
                        options={"require": ["exp", "sub"], "verify_aud": False})
    iss = claims.get("iss")
    if iss and not (iss.startswith(origin)):
        raise jwt.InvalidIssuerError("Unexpected token issuer")
    return claims


async def neon_auth_login(db: AsyncSession, *, token: str, remember_me: bool, user_agent: str, ip: str) -> LoginResult:
    """Sign in with a Neon Auth JWT. The app still issues its own session and applies
    approval, RBAC/ABAC and household isolation exactly as for other methods."""
    s = get_settings()
    if not s.neon_auth_enabled:
        raise AppError("Neon Auth sign-in is not configured on this server.", code="NEON_AUTH_DISABLED", status_code=503)
    try:
        claims = await asyncio.to_thread(_verify_neon_token_sync, token)
    except Exception as exc:
        log.warning("Neon Auth token rejected: %s", exc)
        raise Unauthorized("Sign-in could not be verified. Please try again.", code="NEON_TOKEN_INVALID")
    email = claims.get("email")
    if not email:
        raise Unauthorized("The sign-in token has no email address.", code="NEON_TOKEN_INVALID")
    email = users.normalize_email(email)
    verified = bool(claims.get("emailVerified") or claims.get("email_verified"))
    owner = await users.email_owner(db, email)
    if owner is not None:
        if not verified:
            raise Conflict("This email already has an account. Verify your email with Neon Auth first, or sign in "
                           "with your User ID and password.", code="EMAIL_NOT_VERIFIED")
        user = await users.get(db, owner.user_id)
        if user.auth_provider == "password" and user.status != UserStatus.ACTIVE:
            raise Conflict("An account with this email is awaiting approval.", code="ACCOUNT_PENDING_PASSWORD")
        owner.verified = True
    else:
        login_id = await users.unique_login_id(db, email.split("@")[0])
        name = (claims.get("name") or email.split("@")[0])[:120]
        user = User(user_id=login_id, full_name=name, status=UserStatus.PENDING, auth_provider="neon")
        db.add(user)
        await db.flush()
        db.add(UserEmail(user_id=user.id, email=email, is_primary=True, verified=verified, added_at=utcnow()))
        await db.flush()
        await assign_role(db, user, RoleCode.MEMBER)
        audit_service.log(db, "auth.register", actor=user, entity_type="user", entity_id=user.id,
                          details={"user_id": login_id, "method": "neon_auth"}, ip=ip)
        await notification_service.notify_approvers(
            db, None, "user.pending", f"New registration: {user.full_name}",
            f"{user.full_name} ({crypto.mask_email(email)}) signed up with Neon Auth and is waiting for approval.",
            link="/admin.html#users", dedupe_key=f"pending:{user.id}")
    await users.reload(db, user)
    check_account_usable(user)
    user.last_login_at = utcnow()
    sess, refresh = await session_service.create_session(db, user.id, remember_me=remember_me, user_agent=user_agent,
                                                         ip=ip, auth_method="neon")
    _record(db, email, user, ip, True, "neon_auth")
    audit_service.log(db, "auth.login", actor=user, entity_type="session", entity_id=sess.id,
                      details={"method": "neon_auth", "remember_me": remember_me, "device": sess.device_label}, ip=ip)
    await db.commit()
    return LoginResult(user, sess, refresh)
