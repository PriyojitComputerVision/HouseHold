"""User administration (approval, creation, roles, status, permissions, emails,
password resets), households, admin session management. All endpoints guarded."""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, client_ip
from app.api.guards import ADMIN_UP, SUPER, guard
from app.api.v1.serializers import jsonable, session_out, user_out
from app.core.errors import NotFound
from app.models import Household
from app.models.enums import Perm
from app.repositories import user_repository as users
from app.services import (
    audit_service,
    bootstrap_service,
    permission_service,
    session_service,
    user_service,
)
from app.services.rbac_service import AuthContext

router = APIRouter(prefix="/users", tags=["users"])
UsersList = guard("user", "list", roles=ADMIN_UP, perm=Perm.USERS_MANAGE)
UsersManage = guard("user", "list", roles=ADMIN_UP, perm=Perm.USERS_MANAGE)  # record-level ABAC in services


class ApproveIn(BaseModel):
    user_pk: int
    household_id: int | None = None


class RejectIn(BaseModel):
    user_pk: int
    reason: str | None = Field(default=None, max_length=300)


class CreateUserIn(BaseModel):
    user_id: str = Field(min_length=3, max_length=40)
    full_name: str = Field(min_length=2, max_length=120)
    email: str | None = Field(default=None, max_length=254)
    temporary_password: str | None = Field(default=None, max_length=128)
    date_of_birth: date
    relationship: str | None = Field(default=None, max_length=40)
    role: str = "MEMBER"
    status: str = "ACTIVE"
    household_id: int | None = None


class StatusIn(BaseModel):
    status: str


class RoleIn(BaseModel):
    role: str


class HouseholdIn(BaseModel):
    household_id: int


class PermissionsIn(BaseModel):
    changes: dict[str, bool | None]


class TempPasswordIn(BaseModel):
    password: str | None = Field(default=None, max_length=128)


class EmailIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    make_primary: bool = False
    merge_pending_duplicate: bool = False


class DeleteUserIn(BaseModel):
    confirm_user_id: str = Field(min_length=1, max_length=40)
    delete_records: bool = False


class ProfileIn(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=25)
    # WhatsApp: same as the phone number (true), or a different number given in ``whatsapp`` (false).
    whatsapp_same_as_phone: bool | None = None
    whatsapp: str | None = Field(default=None, max_length=25)
    date_of_birth: date | None = None
    relationship: str | None = Field(default=None, max_length=40, description="Empty string clears it")


@router.get("")
async def list_users(db: DB, status: str | None = None, ctx: AuthContext = UsersList):
    return [user_out(u, detailed=True) for u in await user_service.list_users(db, ctx, status)]


@router.get("/pending")
async def pending(db: DB, ctx: AuthContext = UsersList):
    return [user_out(u, detailed=True) for u in await user_service.list_users(db, ctx, "PENDING")]


@router.get("/members")
async def members(db: DB, ctx: AuthContext = guard("member", "list")):
    """Household members for 'Paid by' pickers (any active member)."""
    return [{"id": u.id, "full_name": u.full_name, "user_id": u.user_id, "status": u.status}
            for u in await users.household_users(db, ctx.household_id) if u.status in ("ACTIVE", "DISABLED")]


@router.get("/permissions")
async def permission_catalog(ctx: AuthContext = UsersList):
    return permission_service.catalog()


@router.post("/approve")
async def approve(body: ApproveIn, request: Request, db: DB, ctx: AuthContext = UsersManage):
    return user_out(await user_service.approve(db, ctx, body.user_pk, body.household_id, client_ip(request)))


@router.post("/reject")
async def reject(body: RejectIn, request: Request, db: DB, ctx: AuthContext = UsersManage):
    return user_out(await user_service.reject(db, ctx, body.user_pk, body.reason, client_ip(request)))


@router.post("/create", status_code=201)
async def create(body: CreateUserIn, request: Request, db: DB,
                 ctx: AuthContext = guard("user", "create", roles=ADMIN_UP, perm=Perm.USERS_MANAGE)):
    user, password = await user_service.create_user(
        db, ctx, user_id=body.user_id, full_name=body.full_name, email=body.email,
        temporary_password=body.temporary_password, role=body.role, status=body.status,
        household_id=body.household_id, date_of_birth=body.date_of_birth, relationship=body.relationship,
        ip=client_ip(request))
    return {"user": user_out(user, detailed=True), "temporary_password": password,
            "message": "Give these credentials to the user in person. They must change the password at first login. "
                       "This password will not be shown again."}


@router.get("/password-resets")
async def password_resets(db: DB, ctx: AuthContext = UsersList):
    return [{"id": r.id, "status": r.status, "requested_at": jsonable(r.requested_at),
             "issued_at": jsonable(r.issued_at), "expires_at": jsonable(r.expires_at), "user": user_out(u)}
            for r, u in await user_service.pending_resets(db, ctx)]


@router.get("/{user_pk}")
async def get_user(user_pk: int, db: DB, ctx: AuthContext = UsersManage):
    target = await user_service.get_managed_user(db, ctx, user_pk)
    out = user_out(target, detailed=True)
    out["permission_overrides"] = await permission_service.user_overrides(db, target.id)
    out["effective_permissions"] = sorted(await permission_service.effective_permissions(db, target))
    return out


@router.patch("/{user_pk}")
async def update_user(user_pk: int, body: ProfileIn, request: Request, db: DB, ctx: AuthContext = UsersManage):
    target = await user_service.get_managed_user(db, ctx, user_pk)
    return user_out(await user_service.update_profile(db, ctx, target, full_name=body.full_name, phone=body.phone,
                                                      whatsapp=body.whatsapp,
                                                      whatsapp_same_as_phone=body.whatsapp_same_as_phone,
                                                      date_of_birth=body.date_of_birth,
                                                      relationship=body.relationship, ip=client_ip(request)),
                    detailed=True)


@router.post("/{user_pk}/status")
async def set_status(user_pk: int, body: StatusIn, request: Request, db: DB, ctx: AuthContext = UsersManage):
    return user_out(await user_service.set_status(db, ctx, user_pk, body.status, client_ip(request)))


@router.post("/{user_pk}/role")
async def set_role(user_pk: int, body: RoleIn, request: Request, db: DB,
                   ctx: AuthContext = guard("user", "list", roles=SUPER, perm=Perm.USERS_MANAGE)):
    return user_out(await user_service.change_role(db, ctx, user_pk, body.role, client_ip(request)))


@router.post("/{user_pk}/household")
async def set_household(user_pk: int, body: HouseholdIn, request: Request, db: DB,
                        ctx: AuthContext = guard("household", "manage", roles=SUPER)):
    return user_out(await user_service.move_household(db, ctx, user_pk, body.household_id, client_ip(request)))


@router.get("/{user_pk}/permissions")
async def get_permissions(user_pk: int, db: DB, ctx: AuthContext = guard("permission", "manage", roles=SUPER)):
    target = await user_service.get_managed_user(db, ctx, user_pk)
    return {"overrides": await permission_service.user_overrides(db, target.id),
            "role_defaults": sorted(await permission_service.role_permissions(db, target.role)),
            "effective": sorted(await permission_service.effective_permissions(db, target))}


@router.put("/{user_pk}/permissions")
async def put_permissions(user_pk: int, body: PermissionsIn, request: Request, db: DB,
                          ctx: AuthContext = guard("permission", "manage", roles=SUPER)):
    target = await user_service.get_managed_user(db, ctx, user_pk)
    overrides = await permission_service.set_user_permissions(db, ctx.user, target, body.changes)
    audit_service.log(db, "user.permissions_changed", actor=ctx.user, entity_type="user", entity_id=target.id,
                      details={"changes": body.changes}, ip=client_ip(request))
    await db.commit()
    return {"overrides": overrides, "effective": sorted(await permission_service.effective_permissions(db, target))}


@router.post("/{user_pk}/temporary-password")
async def temporary_password(user_pk: int, body: TempPasswordIn, request: Request, db: DB,
                             ctx: AuthContext = UsersManage):
    user, pwd = await user_service.set_temporary_password(db, ctx, user_pk, body.password, client_ip(request))
    return {"user": user_out(user), "temporary_password": pwd,
            "message": "Give this password to the user in person. It must be changed at the next sign-in."}


@router.post("/{user_pk}/reset-code")
async def reset_code(user_pk: int, request: Request, db: DB, ctx: AuthContext = UsersManage):
    user, code, expires = await user_service.issue_reset_code(db, ctx, user_pk, client_ip(request))
    return {"user": user_out(user), "reset_code": code, "expires_at": jsonable(expires),
            "message": "Give this one-time code to the user. They can use it on the Forgot Password page within 24 hours."}


@router.post("/{user_pk}/emails")
async def add_email(user_pk: int, body: EmailIn, request: Request, db: DB, ctx: AuthContext = UsersManage):
    user = await user_service.add_email(db, ctx, user_pk, body.email, make_primary=body.make_primary,
                                        merge_pending_duplicate=body.merge_pending_duplicate, ip=client_ip(request))
    return user_out(user, detailed=True)


@router.post("/{user_pk}/emails/{email_id}/primary")
async def primary_email(user_pk: int, email_id: int, request: Request, db: DB, ctx: AuthContext = UsersManage):
    target = await user_service.get_managed_user(db, ctx, user_pk)
    return user_out(await user_service.set_primary_email(db, ctx.user, target, email_id, client_ip(request)), detailed=True)


@router.delete("/{user_pk}/emails/{email_id}")
async def remove_email(user_pk: int, email_id: int, request: Request, db: DB, ctx: AuthContext = UsersManage):
    return user_out(await user_service.remove_email(db, ctx, user_pk, email_id, client_ip(request)), detailed=True)


@router.post("/{user_pk}/delete")
async def delete_user(user_pk: int, body: DeleteUserIn, request: Request, db: DB, ctx: AuthContext = UsersManage):
    """Admin only: permanently delete an account, optionally with all of their records."""
    return await user_service.delete_user(db, ctx, user_pk, confirm_user_id=body.confirm_user_id,
                                          delete_records=body.delete_records, ip=client_ip(request))


@router.get("/{user_pk}/sessions")
async def user_sessions(user_pk: int, db: DB,
                        ctx: AuthContext = guard("session", "manage_others", roles=ADMIN_UP, perm=Perm.USERS_MANAGE)):
    target = await user_service.get_managed_user(db, ctx, user_pk)
    return [session_out(s, None) for s in await session_service.list_sessions(db, target.id)]


@router.post("/{user_pk}/sessions/revoke-all")
async def revoke_user_sessions(user_pk: int, request: Request, db: DB,
                               ctx: AuthContext = guard("session", "manage_others", roles=ADMIN_UP,
                                                        perm=Perm.USERS_MANAGE)):
    target = await user_service.get_managed_user(db, ctx, user_pk)
    n = await session_service.revoke_all(db, target.id, "revoked_by_admin")
    audit_service.log(db, "session.revoke_all_by_admin", actor=ctx.user, entity_type="user", entity_id=target.id,
                      details={"count": n}, ip=client_ip(request))
    await db.commit()
    return {"message": f"Revoked {n} session(s)."}


# ------------------------------------------------------------------ households (Super Admin)
households_router = APIRouter(prefix="/households", tags=["households"])


class NewHousehold(BaseModel):
    name: str = Field(min_length=2, max_length=120)


@households_router.get("")
async def list_households(db: DB, ctx: AuthContext = guard("household", "manage", roles=SUPER)):
    rows = await db.scalars(select(Household).order_by(Household.id))
    return [{"id": h.id, "name": h.name, "currency": h.currency, "is_active": h.is_active} for h in rows]


@households_router.post("", status_code=201)
async def create_household(body: NewHousehold, request: Request, db: DB,
                           ctx: AuthContext = guard("household", "manage", roles=SUPER)):
    hh = await bootstrap_service.create_household(db, body.name.strip(), actor=ctx.user)
    await db.commit()
    return {"id": hh.id, "name": hh.name, "currency": hh.currency}


@households_router.get("/{household_id}")
async def get_household(household_id: int, db: DB, ctx: AuthContext = guard("household", "manage", roles=SUPER)):
    hh = await db.get(Household, household_id)
    if hh is None:
        raise NotFound("Household not found.")
    return {"id": hh.id, "name": hh.name, "currency": hh.currency,
            "members": [user_out(u) for u in await users.household_users(db, hh.id)]}
