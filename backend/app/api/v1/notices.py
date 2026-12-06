"""Notice board API. guard() on every route (RBAC + household ABAC); record-level
checks (household vs. all-households notices) in the service."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.deps import DB, client_ip
from app.api.guards import ADMIN_UP, guard
from app.api.v1.serializers import jsonable
from app.models.enums import Perm
from app.services import notice_service
from app.services.rbac_service import AuthContext

router = APIRouter(prefix="/notices", tags=["notices"])
View = guard("notice", "view")
Manage = guard("notice", "manage", roles=ADMIN_UP, perm=Perm.NOTICES_MANAGE)


class NoticeIn(BaseModel):
    title: str = Field(min_length=1, max_length=150)
    message: str = Field(min_length=1, max_length=5000)
    priority: str = Field(default="info", pattern="^(info|important|urgent)$")
    pinned: bool = False
    starts_at: datetime | None = None
    expires_at: datetime | None = None
    for_all_households: bool = False


class NoticePatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=150)
    message: str | None = Field(default=None, min_length=1, max_length=5000)
    priority: str | None = Field(default=None, pattern="^(info|important|urgent)$")
    pinned: bool | None = None
    is_active: bool | None = None
    starts_at: datetime | None = None
    expires_at: datetime | None = None


@router.get("")
async def list_notices(db: DB, include_inactive: bool = False, ctx: AuthContext = View):
    return jsonable(await notice_service.list_for(db, ctx, include_inactive=include_inactive))


@router.post("", status_code=201)
async def create_notice(body: NoticeIn, request: Request, db: DB, ctx: AuthContext = Manage):
    data = body.model_dump(exclude={"for_all_households"})
    n = await notice_service.create(db, ctx, data, for_all=body.for_all_households, ip=client_ip(request))
    return {"id": n.id, "message": "Notice posted."}


@router.patch("/{notice_id}")
async def update_notice(notice_id: int, body: NoticePatch, request: Request, db: DB, ctx: AuthContext = Manage):
    await notice_service.update(db, ctx, notice_id, body.model_dump(exclude_unset=True), ip=client_ip(request))
    return {"message": "Notice updated."}


@router.delete("/{notice_id}")
async def delete_notice(notice_id: int, request: Request, db: DB, ctx: AuthContext = Manage):
    await notice_service.delete(db, ctx, notice_id, ip=client_ip(request))
    return {"message": "Notice removed."}


@router.post("/{notice_id}/read")
async def read_notice(notice_id: int, db: DB, ctx: AuthContext = View):
    await notice_service.mark_read(db, ctx, notice_id)
    return {"message": "Marked as read."}
