"""Small helpers converting ORM objects into JSON-friendly dicts."""

from __future__ import annotations

from decimal import Decimal

from app.core.timeutils import to_local
from app.models import User, UserSession
from app.services.rbac_service import AuthContext


def jsonable(value):
    """Recursively convert Decimal -> "0.00" string and datetimes -> IST ISO strings."""
    from datetime import date, datetime

    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, datetime):
        return to_local(value).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {k if not isinstance(k, (date, datetime)) else k.isoformat(): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if hasattr(value, "__table__"):
        return {c.name: jsonable(getattr(value, c.key, None)) for c in value.__table__.columns
                if c.name not in ("password_hash", "refresh_token_hash", "previous_token_hash", "code_hash")}
    return value


def user_out(u: User, *, detailed: bool = False) -> dict:
    out = {
        "id": u.id, "user_id": u.user_id, "full_name": u.full_name, "email": u.email,
        "status": u.status, "role": u.role,
        "effective_role": u.status if u.status != "ACTIVE" else u.role,
        "household_id": u.household_id,
        "date_of_birth": jsonable(u.date_of_birth),
        "relationship": u.relationship_label,
        "household_name": u.membership.household.name if u.membership and u.membership.household else None,
    }
    if detailed:
        out.update({
            "emails": [{"id": e.id, "email": e.email, "is_primary": e.is_primary, "verified": e.verified,
                        "added_at": jsonable(e.added_at)} for e in u.emails],
            "phone": u.phone, "whatsapp": u.whatsapp_number, "whatsapp_same_as_phone": u.whatsapp_same_as_phone,
            "auth_provider": u.auth_provider, "google_linked": bool(u.google_sub),
            "has_password": bool(u.password_hash), "must_change_password": u.must_change_password,
            "last_login_at": jsonable(u.last_login_at), "created_at": jsonable(u.created_at),
            "approved_at": jsonable(u.approved_at), "password_changed_at": jsonable(u.password_changed_at),
            "locked": bool(u.locked_until),
        })
    return out


def me_out(ctx: AuthContext) -> dict:
    out = user_out(ctx.user, detailed=True)
    out["permissions"] = sorted(ctx.permissions)
    out["is_admin"] = ctx.is_admin
    out["is_super_admin"] = ctx.is_super_admin
    out["session"] = {"id": ctx.session.id, "remember_me": ctx.session.remember_me,
                      "expires_at": jsonable(ctx.session.expires_at)} if ctx.session else None
    return out


def session_out(s: UserSession, current_id: str | None) -> dict:
    return {"id": s.id, "device": s.device_label, "user_agent": s.user_agent, "ip_address": s.ip_address,
            "auth_method": s.auth_method, "remember_me": s.remember_me, "created_at": jsonable(s.created_at),
            "last_used_at": jsonable(s.last_used_at), "expires_at": jsonable(s.expires_at),
            "revoked_at": jsonable(s.revoked_at), "revoked_reason": s.revoked_reason, "current": s.id == current_id}
