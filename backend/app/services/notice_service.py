"""Notice board. Everyone sees active notices for their household plus global ones;
people with notices.manage post/edit/remove household notices; global notices
(shown to every household) are Super Admin only."""

from __future__ import annotations

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound, ValidationFailed
from app.core.timeutils import utcnow
from app.models import Notice, NoticeRead, User
from app.models.notice import NOTICE_PRIORITIES
from app.repositories import user_repository as users
from app.services import abac_service, audit_service, notification_service
from app.services.abac_service import Resource
from app.services.rbac_service import AuthContext

_ORDER = {"urgent": 0, "important": 1, "info": 2}


def _res(n: Notice | None, household_id: int | None) -> Resource:
    return Resource(type="notice", household_id=n.household_id if n else household_id)


def to_out(n: Notice, read_ids: set[int], names: dict, ctx: AuthContext) -> dict:
    now = utcnow()
    live = n.is_active and (n.starts_at is None or n.starts_at <= now) and (n.expires_at is None or n.expires_at > now)
    return {"id": n.id, "title": n.title, "message": n.message, "priority": n.priority, "pinned": n.pinned,
            "is_active": n.is_active, "live": live, "for_all_households": n.household_id is None,
            "starts_at": n.starts_at, "expires_at": n.expires_at, "created_at": n.created_at, "updated_at": n.updated_at,
            "author": names.get(n.created_by_id, "Administrator"), "read": n.id in read_ids,
            "can_manage": abac_service.is_allowed(ctx, _res(n, None), "manage")}


async def _names(db: AsyncSession) -> dict:
    return {u.id: u.full_name for u in await db.scalars(select(User))}


async def list_for(db: AsyncSession, ctx: AuthContext, *, include_inactive: bool = False) -> list[dict]:
    abac_service.authorize(ctx, _res(None, ctx.household_id), "view")
    stmt = select(Notice).where(or_(Notice.household_id == ctx.household_id, Notice.household_id.is_(None)))
    rows = list(await db.scalars(stmt))
    read_ids = set(await db.scalars(select(NoticeRead.notice_id).where(NoticeRead.user_id == ctx.user.id)))
    names = await _names(db)
    out = [to_out(n, read_ids, names, ctx) for n in rows]
    if not include_inactive:
        out = [o for o in out if o["live"]]
    else:
        out = [o for o in out if o["live"] or o["can_manage"]]
    out.sort(key=lambda o: (not o["pinned"], _ORDER.get(o["priority"], 9), -(o["created_at"].timestamp())))
    return out


def _clean(data: dict) -> dict:
    if "priority" in data and data["priority"] not in NOTICE_PRIORITIES:
        raise ValidationFailed("Priority must be info, important or urgent.")
    s, e = data.get("starts_at"), data.get("expires_at")
    if s and e and e <= s:
        raise ValidationFailed("The end time must be after the start time.")
    return data


async def create(db: AsyncSession, ctx: AuthContext, data: dict, *, for_all: bool, ip: str = "") -> Notice:
    hid = None if for_all else ctx.household_id
    abac_service.authorize(ctx, _res(None, hid), "manage")
    n = Notice(household_id=hid, created_by_id=ctx.user.id, **_clean(data))
    db.add(n)
    await db.flush()
    audit_service.log(db, "notice.create", actor=ctx.user, entity_type="notice", entity_id=n.id,
                      details={"title": n.title, "priority": n.priority, "for_all": for_all}, ip=ip)
    if n.priority in ("important", "urgent"):
        targets = await users.household_users(db, hid) if hid else list(await db.scalars(select(User)))
        for u in targets:
            if u.id != ctx.user.id and u.status == "ACTIVE":
                await notification_service.notify(db, u.id, "notice", f"📢 {n.title}", n.message[:180],
                                                  household_id=u.household_id, link="/notices.html")
    await db.commit()
    return n


async def _get(db: AsyncSession, ctx: AuthContext, notice_id: int, action: str) -> Notice:
    n = await db.get(Notice, notice_id)
    if n is None or (n.household_id is not None and n.household_id != ctx.household_id):
        raise NotFound("Notice not found.")
    abac_service.authorize(ctx, _res(n, None), action)
    return n


async def update(db: AsyncSession, ctx: AuthContext, notice_id: int, data: dict, ip: str = "") -> Notice:
    n = await _get(db, ctx, notice_id, "manage")
    for k, v in _clean(data).items():
        setattr(n, k, v)
    audit_service.log(db, "notice.update", actor=ctx.user, entity_type="notice", entity_id=n.id,
                      details={k: str(v) for k, v in data.items()}, ip=ip)
    await db.commit()
    return n


async def delete(db: AsyncSession, ctx: AuthContext, notice_id: int, ip: str = "") -> None:
    n = await _get(db, ctx, notice_id, "manage")
    audit_service.log(db, "notice.delete", actor=ctx.user, entity_type="notice", entity_id=n.id,
                      details={"title": n.title}, ip=ip)
    await db.delete(n)
    await db.commit()


async def mark_read(db: AsyncSession, ctx: AuthContext, notice_id: int) -> None:
    await _get(db, ctx, notice_id, "view")
    exists = await db.scalar(select(NoticeRead).where(NoticeRead.notice_id == notice_id, NoticeRead.user_id == ctx.user.id))
    if not exists:
        db.add(NoticeRead(notice_id=notice_id, user_id=ctx.user.id, read_at=utcnow()))
        await db.commit()


