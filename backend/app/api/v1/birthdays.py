"""Household birthdays: who is next, Google Calendar links, and whose birthday is still missing."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import DB
from app.api.guards import guard
from app.services import birthday_service
from app.services.rbac_service import AuthContext

router = APIRouter(prefix="/birthdays", tags=["birthdays"])


@router.get("")
async def list_birthdays(db: DB, ctx: AuthContext = guard("birthday", "list")):
    data = await birthday_service.upcoming(db, ctx.household_id)
    if not ctx.has("users.manage"):
        data["missing"] = []  # only people who can fix it see who is missing
    return data
