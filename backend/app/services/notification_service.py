from __future__ import annotations

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutils import utcnow
from app.models import Notification, User
from app.models.enums import Perm, RoleCode
from app.repositories import user_repository as users
from app.services import permission_service


async def notify(db: AsyncSession, user_id: int, type_: str, title: str, message: str = "", *,
                 household_id: int | None = None, link: str | None = None, dedupe_key: str | None = None) -> None:
    if dedupe_key:
        exists = await db.scalar(select(Notification.id).where(Notification.user_id == user_id,
                                                               Notification.dedupe_key == dedupe_key))
        if exists:
            return
    db.add(Notification(user_id=user_id, household_id=household_id, type=type_, title=title[:200],
                        message=message, link=link, dedupe_key=dedupe_key, created_at=utcnow()))


async def approvers(db: AsyncSession, household_id: int | None) -> list[User]:
    """Super Admins plus Admins holding users.manage (in the household, or any household
    when the subject has none yet, e.g. new registrations)."""
    result: dict[int, User] = {u.id: u for u in await users.super_admins(db)}
    stmt = select(User).where(User.status == "ACTIVE")
    for u in (await db.scalars(stmt)).unique():
        if u.id in result or u.role != RoleCode.ADMIN:
            continue
        if household_id is not None and u.household_id != household_id:
            continue
        if Perm.USERS_MANAGE in await permission_service.effective_permissions(db, u):
            result[u.id] = u
    return list(result.values())


async def notify_approvers(db: AsyncSession, household_id: int | None, type_: str, title: str, message: str,
                           link: str | None = None, dedupe_key: str | None = None) -> None:
    for admin in await approvers(db, household_id):
        await notify(db, admin.id, type_, title, message, household_id=admin.household_id, link=link,
                     dedupe_key=dedupe_key)


async def list_for(db: AsyncSession, user_id: int, unread_only: bool = False, limit: int = 50) -> list[Notification]:
    stmt = select(Notification).where(Notification.user_id == user_id)
    if unread_only:
        stmt = stmt.where(Notification.read_at.is_(None))
    return list(await db.scalars(stmt.order_by(Notification.created_at.desc()).limit(limit)))


async def unread_count(db: AsyncSession, user_id: int) -> int:
    return await db.scalar(select(func.count(Notification.id)).where(
        Notification.user_id == user_id, Notification.read_at.is_(None))) or 0


async def mark_read(db: AsyncSession, user_id: int, ids: list[int] | None) -> None:
    stmt = update(Notification).where(Notification.user_id == user_id, Notification.read_at.is_(None))
    if ids:
        stmt = stmt.where(Notification.id.in_(ids))
    await db.execute(stmt.values(read_at=utcnow()))
