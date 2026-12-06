"""Effective permission calculation: role defaults (role_permissions) plus
per-user grants/revocations (user_permissions)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Forbidden, ValidationFailed
from app.core.timeutils import utcnow
from app.models import Permission, Role, RolePermission, User, UserPermission
from app.models.enums import PERMISSION_DESCRIPTIONS, Perm, RoleCode, UserStatus


async def role_permissions(db: AsyncSession, role_code: str) -> set[str]:
    rows = await db.scalars(
        select(Permission.code).join(RolePermission, RolePermission.permission_id == Permission.id)
        .join(Role, Role.id == RolePermission.role_id).where(Role.code == role_code))
    return set(rows)


async def user_overrides(db: AsyncSession, user_id: int) -> dict[str, bool]:
    rows = await db.scalars(select(UserPermission).where(UserPermission.user_id == user_id))
    return {r.permission.code: r.granted for r in rows}


async def effective_permissions(db: AsyncSession, user: User) -> set[str]:
    if user.status != UserStatus.ACTIVE:
        return set()
    if user.role == RoleCode.SUPER_ADMIN:
        return {p.value for p in Perm}
    # Members can never hold administrative permissions, even through overrides.
    if user.role != RoleCode.ADMIN:
        return set()
    perms = await role_permissions(db, user.role)
    for code, granted in (await user_overrides(db, user.id)).items():
        if granted:
            perms.add(code)
        else:
            perms.discard(code)
    return perms


def catalog() -> list[dict]:
    return [{"code": p.value, "description": PERMISSION_DESCRIPTIONS[p]} for p in Perm]


async def set_user_permissions(db: AsyncSession, actor: User, target: User,
                               changes: dict[str, bool | None]) -> dict[str, bool]:
    """Grant (True), revoke (False) or reset to the role default (None). Super Admin only."""
    if actor.role != RoleCode.SUPER_ADMIN:
        raise Forbidden("Only the Super Admin can change permissions.")
    if target.role == RoleCode.SUPER_ADMIN:
        raise Forbidden("Super Admin permissions cannot be changed.")
    if target.role != RoleCode.ADMIN:
        raise ValidationFailed("Permissions can only be granted to Admins. Promote the user to Admin first.")
    valid = {p.value for p in Perm}
    perm_ids = {p.code: p.id for p in await db.scalars(select(Permission))}
    for code, value in changes.items():
        if code not in valid:
            raise ValidationFailed(f"Unknown permission: {code}")
        existing = await db.scalar(select(UserPermission).where(
            UserPermission.user_id == target.id, UserPermission.permission_id == perm_ids[code]))
        if value is None:
            if existing:
                await db.delete(existing)
        elif existing:
            existing.granted = value
            existing.granted_by_id = actor.id
            existing.updated_at = utcnow()
        else:
            db.add(UserPermission(user_id=target.id, permission_id=perm_ids[code], granted=value,
                                  granted_by_id=actor.id, updated_at=utcnow()))
    await db.flush()
    return await user_overrides(db, target.id)
