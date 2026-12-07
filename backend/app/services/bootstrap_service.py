"""Idempotent bootstrap: roles, permissions, default household and the Super Admin.

The Super Admin is defined explicitly by SUPER_ADMIN_USER_ID / SUPER_ADMIN_EMAIL.
The first person to register never becomes Super Admin. If a Super Admin already
exists nothing is changed, so an existing Super Admin can never be overwritten.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.timeutils import utcnow
from app.models import (
    Household,
    HouseholdMember,
    MLSettings,
    Permission,
    Role,
    RolePermission,
    User,
    UserEmail,
    UserRole,
)
from app.models.enums import DEFAULT_ROLE_PERMISSIONS, PERMISSION_DESCRIPTIONS, Perm, RoleCode, UserStatus
from app.repositories import user_repository as users
from app.services import audit_service, category_service

log = logging.getLogger("app.bootstrap")

ROLE_DESCRIPTIONS = {
    RoleCode.SUPER_ADMIN: "Full control of the application",
    RoleCode.ADMIN: "Manages household operations as permitted by the Super Admin",
    RoleCode.MEMBER: "Household member",
    RoleCode.PENDING: "Registration awaiting approval",
    RoleCode.REJECTED: "Registration rejected",
    RoleCode.DISABLED: "Account disabled",
}


async def seed_roles_and_permissions(db: AsyncSession) -> None:
    roles = {r.code: r for r in await db.scalars(select(Role))}
    for code in RoleCode:
        if code.value not in roles:
            r = Role(code=code.value, description=ROLE_DESCRIPTIONS[code])
            db.add(r)
            roles[code.value] = r
    perms = {p.code: p for p in await db.scalars(select(Permission))}
    for p in Perm:
        if p.value not in perms:
            obj = Permission(code=p.value, description=PERMISSION_DESCRIPTIONS[p])
            db.add(obj)
            perms[p.value] = obj
    await db.flush()
    existing = {(rp.role_id, rp.permission_id) for rp in await db.scalars(select(RolePermission))}
    for role_code, perm_set in DEFAULT_ROLE_PERMISSIONS.items():
        for p in perm_set:
            key = (roles[role_code.value].id, perms[p.value].id)
            if key not in existing:
                db.add(RolePermission(role_id=key[0], permission_id=key[1]))
    await db.flush()


async def create_household(db: AsyncSession, name: str, actor: User | None = None) -> Household:
    hh = Household(name=name, currency=get_settings().default_currency)
    db.add(hh)
    await db.flush()
    await category_service.seed_defaults(db, hh.id)
    db.add(MLSettings(household_id=hh.id, training_enabled=False, updated_at=utcnow()))
    audit_service.log(db, "household.create", actor=actor, household_id=hh.id, entity_type="household",
                      entity_id=hh.id, details={"name": name})
    await db.flush()
    return hh


async def default_household(db: AsyncSession) -> Household:
    hh = await db.scalar(select(Household).order_by(Household.id).limit(1))
    if hh is None:
        hh = await create_household(db, get_settings().default_household_name)
    return hh


async def assign_role(db: AsyncSession, user: User, code: str, actor: User | None = None) -> None:
    role = await users.role_by_code(db, code)
    link = await db.scalar(select(UserRole).where(UserRole.user_id == user.id))
    if link is None:
        db.add(UserRole(user_id=user.id, role_id=role.id, assigned_by_id=actor.id if actor else None,
                        assigned_at=utcnow()))
    else:
        link.role_id = role.id
        link.assigned_by_id = actor.id if actor else None
        link.assigned_at = utcnow()
    await db.flush()
    await users.reload(db, user)


async def assign_household(db: AsyncSession, user: User, household_id: int) -> None:
    m = await db.scalar(select(HouseholdMember).where(HouseholdMember.user_id == user.id))
    if m is None:
        db.add(HouseholdMember(user_id=user.id, household_id=household_id, joined_at=utcnow()))
    else:
        m.household_id = household_id
    await db.flush()
    await users.reload(db, user)


async def bootstrap_super_admin(db: AsyncSession) -> User | None:
    s = get_settings()
    existing = await users.super_admins(db)
    if existing:
        await _initial_password(db, existing[0])
        return existing[0]
    if not s.super_admin_user_id or not s.super_admin_email:
        log.warning("No Super Admin exists and SUPER_ADMIN_USER_ID / SUPER_ADMIN_EMAIL are not set.")
        return None
    hh = await default_household(db)
    login_id = s.super_admin_user_id.strip().lower()
    email = users.normalize_email(s.super_admin_email)
    user = await users.by_login_id(db, login_id) or await users.by_email(db, email)
    if user is None:
        user = User(user_id=login_id, full_name=s.super_admin_full_name, status=UserStatus.ACTIVE,
                    auth_provider="bootstrap", approved_at=utcnow())
        db.add(user)
        await db.flush()
    else:
        user.status = UserStatus.ACTIVE
    if await users.email_owner(db, email) is None:
        db.add(UserEmail(user_id=user.id, email=email, is_primary=True, verified=False, added_at=utcnow()))
    await db.flush()
    await assign_role(db, user, RoleCode.SUPER_ADMIN)
    if user.household_id is None:
        await assign_household(db, user, hh.id)
    audit_service.log(db, "bootstrap.super_admin", household_id=hh.id, entity_type="user", entity_id=user.id,
                      details={"user_id": login_id})
    await _initial_password(db, user)
    return user


async def _initial_password(db: AsyncSession, user: User) -> None:
    """Docker/first-run convenience: SUPER_ADMIN_INITIAL_PASSWORD is applied once, only when the
    account has no password, and must be changed at the first sign-in."""
    import asyncio

    from app.core.security import hash_password, password_problems

    pwd = get_settings().super_admin_initial_password
    if not pwd or user.password_hash:
        return
    if password_problems(pwd, user_id=user.user_id):
        # Nothing derived from the password is logged (CWE-312): only that it was rejected.
        log.warning("SUPER_ADMIN_INITIAL_PASSWORD ignored: it does not meet the password rules "
                    "(length, character mix, not common, no User ID). Choose a stronger one.")
        return
    user.password_hash = await asyncio.to_thread(hash_password, pwd)
    user.must_change_password = True
    user.password_changed_at = utcnow()
    audit_service.log(db, "bootstrap.initial_password", entity_type="user", entity_id=user.id)


async def run(db: AsyncSession) -> User | None:
    await seed_roles_and_permissions(db)
    admin = await bootstrap_super_admin(db)
    await db.commit()
    return admin
