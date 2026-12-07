"""Family contact: call or WhatsApp any member, the family WhatsApp group and video calls."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.deps import DB, client_ip
from app.api.guards import ADMIN_UP, guard
from app.services import family_service
from app.services.rbac_service import AuthContext

router = APIRouter(prefix="/family", tags=["family"])


class LinksIn(BaseModel):
    whatsapp_group_url: str | None = Field(default=None, max_length=300)  # "" clears it
    meet_url: str | None = Field(default=None, max_length=300)
    new_video_room: bool = False  # make a new private video-call link


class ConferenceIn(BaseModel):
    member_ids: list[int] | None = Field(default=None, max_length=100)  # leave out to call everyone
    audio_only: bool = False
    method: str = Field(default="app", pattern="^(app|whatsapp|meet)$")  # app (Jitsi), WhatsApp group, Google Meet


@router.post("/conference")
async def start_conference(body: ConferenceIn, request: Request, db: DB, ctx: AuthContext = guard("family", "call")):
    """Start a conference call: a new private room; the chosen members (everyone by default) are notified."""
    return await family_service.start_conference(db, ctx, body.member_ids, audio_only=body.audio_only,
                                                 method=body.method, ip=client_ip(request))


@router.get("")
async def get_family(db: DB, ctx: AuthContext = guard("family", "view")):
    """Members with one-tap call / WhatsApp links (numbers only within the household) and family call links."""
    return await family_service.family(db, ctx)


@router.put("/links")
async def put_links(body: LinksIn, request: Request, db: DB,
                    ctx: AuthContext = guard("family_links", "edit", roles=ADMIN_UP)):
    return await family_service.update_links(db, ctx, body.model_dump(exclude_unset=True), ip=client_ip(request))
