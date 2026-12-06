"""User lookups shared by services."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto
from app.models import HouseholdMember, Role, User, UserEmail, UserRole
from app.models.enums import RoleCode, UserStatus


def normalize_email(email: str) -> str:
    return crypto.normalize_email(email)


async def get(db: AsyncSession, user_pk: int) -> User | None:
    return await db.get(User, user_pk)


async def reload(db: AsyncSession, user: User) -> User:
    await db.refresh(user, ["role_link", "membership", "emails"])
    return user


async def by_login_id(db: AsyncSession, user_id: str) -> User | None:
    return await db.scalar(select(User).where(User.user_id == user_id.strip().lower()))


async def by_email(db: AsyncSession, email: str) -> User | None:
    return await db.scalar(select(User).join(UserEmail, UserEmail.user_id == User.id)
                           .where(UserEmail.email_hash == crypto.blind_index(email)))


async def by_identifier(db: AsyncSession, identifier: str) -> User | None:
    """Login identifier may be the User ID or any email attached to the account."""
    ident = identifier.strip()
    if "@" in ident:
        return await by_email(db, ident)
    return await by_login_id(db, ident)


async def email_owner(db: AsyncSession, email: str) -> UserEmail | None:
    return await db.scalar(select(UserEmail).where(UserEmail.email_hash == crypto.blind_index(email)))


async def role_by_code(db: AsyncSession, code: str) -> Role:
    role = await db.scalar(select(Role).where(Role.code == code))
    if role is None:
        raise RuntimeError(f"Role {code} missing - run the bootstrap/migrations first")
    return role


async def super_admins(db: AsyncSession) -> list[User]:
    rows = await db.scalars(select(User).join(UserRole, UserRole.user_id == User.id)
                            .join(Role, Role.id == UserRole.role_id).where(Role.code == RoleCode.SUPER_ADMIN))
    return list(rows.unique())


async def household_users(db: AsyncSession, household_id: int, *, active_only: bool = False) -> list[User]:
    stmt = (select(User).join(HouseholdMember, HouseholdMember.user_id == User.id)
            .where(HouseholdMember.household_id == household_id).order_by(func.lower(User.full_name)))
    if active_only:
        stmt = stmt.where(User.status == UserStatus.ACTIVE)
    return list((await db.scalars(stmt)).unique())


async def unique_login_id(db: AsyncSession, base: str) -> str:
    import re

    base = re.sub(r"[^a-z0-9._-]", "", base.lower())[:30] or "user"
    if len(base) < 3:
        base = (base + "user")[:30]
    candidate, n = base, 1
    while await by_login_id(db, candidate) is not None:
        n += 1
        candidate = f"{base}{n}"
    return candidate
