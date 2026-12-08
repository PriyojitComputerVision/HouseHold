"""Family contact: one-tap phone calls, WhatsApp chats, the family WhatsApp group and video calls.

Everything uses free, standard links that open the right app on the person's own device:
* ``tel:`` starts a phone call from the person's phone: the dialler opens with the number filled in
  and one tap on Call dials it (phones never let a website dial without that tap; normal call charges apply);
* ``https://wa.me/<number>`` opens a WhatsApp chat (WhatsApp has no link that starts a call directly;
  the person taps the call button in the chat);
* a Jitsi Meet room (free, open-source, no time limit) is created automatically for each household;
* "New Google Meet" opens a fresh meeting from the person's own Google account.

Phone numbers are encrypted at rest and shown only to members of the same household.
"""

from __future__ import annotations

import re
import secrets

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationFailed
from app.models import Household
from app.models.enums import UserStatus
from app.repositories import user_repository as users
from app.services import audit_service, notification_service
from app.services.rbac_service import AuthContext

JITSI_BASE = "https://meet.jit.si/"
NEW_MEET_URL = "https://meet.google.com/new"
_PHONE = re.compile(r"^\+\d{8,15}$")


def normalize_phone(raw: str | None, field: str = "phone") -> str | None:
    """Tidy a phone number into +<country><number>. A 10-digit Indian mobile number gets +91 automatically."""
    if raw is None:
        return None
    raw = raw.strip()
    if not raw:
        return None
    digits = re.sub(r"[\s\-().]", "", raw)
    if digits.startswith("00"):
        digits = "+" + digits[2:]
    if re.fullmatch(r"0?[6-9]\d{9}", digits):  # Indian mobile, with or without a leading 0
        digits = "+91" + digits[-10:]
    elif re.fullmatch(r"91[6-9]\d{9}", digits):
        digits = "+" + digits
    if not _PHONE.fullmatch(digits):
        what = "WhatsApp number" if field == "whatsapp" else "mobile number"
        raise ValidationFailed(f"Please enter a valid {what}, e.g. 98765 43210 or +91 98765 43210.",
                               details=[{"field": field}])
    return digits


def call_links(phone: str | None, whatsapp: str | None = None) -> dict:
    """Call links: phone calls use the phone number; WhatsApp uses its own number when set, else the phone."""
    whatsapp = whatsapp or phone
    return {"tel_url": f"tel:{phone}" if phone else None,
            "whatsapp_url": f"https://wa.me/{whatsapp.lstrip('+')}" if whatsapp else None}


def whatsapp_message_url(number: str | None, text: str) -> str | None:
    """Opens this person's WhatsApp chat with ``text`` already typed (they still tap Send:
    WhatsApp never lets a website send by itself)."""
    if not number:
        return None
    from urllib.parse import quote

    return f"https://wa.me/{number.lstrip('+')}?text={quote(text, safe='')}"


def _new_room() -> str:
    return "Family" + secrets.token_hex(10)  # hard-to-guess private room name


async def _household(db: AsyncSession, household_id: int) -> Household:
    hh = await db.get(Household, household_id)
    if hh.call_room is None:  # created automatically the first time anyone opens it
        hh.call_room = _new_room()
        await db.commit()
    return hh


def _links(hh: Household) -> dict:
    return {"video_call_url": JITSI_BASE + hh.call_room, "new_meet_url": NEW_MEET_URL,
            "meet_url": hh.meet_url, "whatsapp_group_url": hh.whatsapp_group_url}


async def family(db: AsyncSession, ctx: AuthContext) -> dict:
    hh = await _household(db, ctx.household_id)
    admin = ctx.has("users.manage")
    members = []
    for u in await users.household_users(db, ctx.household_id, active_only=True):
        if u.status != UserStatus.ACTIVE:
            continue
        phone, whatsapp = u.phone, u.whatsapp
        members.append({"id": u.id, "name": u.full_name, "relationship": u.relationship_label,
                        "you": u.id == ctx.user.id, "phone": phone, "has_phone": bool(phone),
                        "whatsapp": whatsapp, "whatsapp_same_as_phone": u.whatsapp_same_as_phone,
                        **call_links(phone, whatsapp)})
    members.sort(key=lambda m: (not m["you"], m["name"].lower()))
    return {"household": hh.name, "links": _links(hh), "members": members,
            "missing_phone": [m["name"] for m in members if not m["has_phone"] and not m["whatsapp"]] if admin else []}


CALL_METHODS = {"app": "app", "whatsapp": "WhatsApp group", "meet": "Google Meet"}


async def start_conference(db: AsyncSession, ctx: AuthContext, member_ids: list[int] | None, *,
                           audio_only: bool = False, method: str = "app", ip: str = "") -> dict:
    """A conference call with the chosen members (everyone in the household by default). ``method``:
    * app      - a fresh private Jitsi room (video or voice);
    * whatsapp - the family WhatsApp group, where the caller starts the group call;
    * meet     - the family's fixed Google Meet link.
    Every chosen member gets an in-app notification with the link to join."""
    if method not in CALL_METHODS:
        raise ValidationFailed("Choose how to call: app, whatsapp or meet.")
    hh = await _household(db, ctx.household_id)
    if method == "whatsapp" and not hh.whatsapp_group_url:
        raise ValidationFailed("Ask an admin to save the family WhatsApp group link first (Home → Family → ⚙️ Links).")
    if method == "meet" and not hh.meet_url:
        raise ValidationFailed("Ask an admin to save a fixed Google Meet link first (Home → Family → ⚙️ Links).")
    people = [u for u in await users.household_users(db, ctx.household_id, active_only=True)
              if u.status == UserStatus.ACTIVE and u.id != ctx.user.id]
    by_id = {u.id: u for u in people}
    if member_ids is None:
        chosen = people  # default: everyone
    else:
        unknown = [i for i in member_ids if i not in by_id and i != ctx.user.id]
        if unknown:
            raise ValidationFailed("Only active members of your household can be added to the call.")
        chosen = [by_id[i] for i in dict.fromkeys(member_ids) if i in by_id]
    if not chosen:
        raise ValidationFailed("Choose at least one person to call.")
    kind = "voice" if audio_only else "video"
    if method == "whatsapp":
        url, how = hh.whatsapp_group_url, "on WhatsApp"
        message = f"Open the family WhatsApp group and join the {kind} call."
    elif method == "meet":
        url, how = hh.meet_url, "on Google Meet"
        message = "Tap to join the family Google Meet now."
    else:
        url = JITSI_BASE + "FamilyCall" + secrets.token_hex(10)
        if audio_only:
            url += "#config.startWithVideoMuted=true"
        how, message = f"({kind} call)", "Tap to join the conference call now."
    for u in chosen:
        await notification_service.notify(
            db, u.id, "call", f"📞 {ctx.user.full_name} is calling the family {how}", message,
            household_id=ctx.household_id, link=url)
    audit_service.log(db, "family.conference_start", actor=ctx.user, ip=ip,
                      details={"members": len(chosen), "kind": kind, "method": method})
    await db.commit()
    names = [u.full_name for u in chosen]
    share_text = f"Join our family {kind} call now: {url}"
    return {"url": url, "kind": kind, "method": method, "invited": names, "share_text": share_text,
            # One tap per person: each opens that person's WhatsApp chat with the invite typed in.
            "invites": [{"id": u.id, "name": u.full_name,
                         "whatsapp_url": whatsapp_message_url(u.whatsapp, share_text)} for u in chosen]}


def _check_url(url: str | None, prefix: str, what: str) -> str | None:
    if url is None or not url.strip():
        return None
    url = url.strip()
    if not url.startswith(prefix) or len(url) > 300 or any(c.isspace() for c in url):
        raise ValidationFailed(f"That does not look like a {what} link (it should start with {prefix}).")
    return url


async def update_links(db: AsyncSession, ctx: AuthContext, data: dict, ip: str = "") -> dict:
    hh = await _household(db, ctx.household_id)
    if "whatsapp_group_url" in data:
        hh.whatsapp_group_url = _check_url(data["whatsapp_group_url"], "https://chat.whatsapp.com/", "WhatsApp group invite")
    if "meet_url" in data:
        hh.meet_url = _check_url(data["meet_url"], "https://meet.google.com/", "Google Meet")
    if data.get("new_video_room"):
        hh.call_room = _new_room()  # e.g. if the old link was shared outside the family
    audit_service.log(db, "family.links_update", actor=ctx.user, ip=ip,
                      details={k: bool(v) for k, v in data.items()})
    await db.commit()
    return _links(hh)
