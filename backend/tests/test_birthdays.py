"""Birthdays: required for new accounts, admin can fill in missing ones, calendar link, 7-day reminders."""

from __future__ import annotations

from datetime import date, timedelta

from app.services.birthday_service import age_on, birthday_in, next_birthday

PASSWORD = "Str0ng!Passw0rd"


def _dob_in(days: int, years_ago: int = 40) -> date:
    from app.core.timeutils import today

    d = today() + timedelta(days=days)
    return birthday_in(d, d.year - years_ago)


def test_next_birthday_and_leap_day():
    assert next_birthday(date(1990, 3, 10), date(2026, 3, 9)) == date(2026, 3, 10)
    assert next_birthday(date(1990, 3, 10), date(2026, 3, 11)) == date(2027, 3, 10)
    assert birthday_in(date(1992, 2, 29), 2027) == date(2027, 2, 28)
    assert birthday_in(date(1992, 2, 29), 2028) == date(2028, 2, 29)
    assert age_on(date(1960, 12, 31), date(2026, 12, 30)) == 65


def test_date_of_birth_is_required_and_validated(client):
    admin = client.super_admin()
    anon = client.browser()
    body = {"user_id": "nobday", "full_name": "No Birthday", "email": "nob@example.com", "password": PASSWORD,
            "confirm_password": PASSWORD}
    assert anon.post("/api/v1/auth/register", json=body).status_code == 422
    future = (date.today() + timedelta(days=30)).isoformat()
    r = anon.post("/api/v1/auth/register", json={**body, "date_of_birth": future})
    assert r.status_code == 422 and "future" in r.json()["error"]["message"]
    assert admin.post("/api/v1/users/create", json={"user_id": "kid", "full_name": "Kid"}).status_code == 422


def test_admin_fills_missing_birthday_and_members_see_calendar_link(client):
    admin = client.super_admin()
    member = client.make_user(admin, "bmember")
    # The bootstrap Super Admin has no birthday yet: the admin sees it in "missing", members do not.
    data = admin.get("/api/v1/birthdays").json()
    assert any(m["name"] for m in data["missing"])
    assert member.get("/api/v1/birthdays").json()["missing"] == []
    me = admin.get("/api/v1/auth/me").json()
    # Your own birthday is set on your profile; the admin "manage user" route is for other people.
    assert admin.patch(f"/api/v1/users/{me['id']}", json={"date_of_birth": "1970-01-01"}).status_code in (403, 404)
    r = admin.patch("/api/v1/auth/me", json={"date_of_birth": _dob_in(3).isoformat()})
    assert r.status_code == 200 and r.json()["date_of_birth"] == _dob_in(3).isoformat()
    # An admin sets a member's missing birthday.
    mid = next(u["id"] for u in admin.get("/api/v1/users").json() if u["user_id"] == "bmember")
    assert admin.patch(f"/api/v1/users/{mid}", json={"date_of_birth": "1988-09-09"}).json()["date_of_birth"] == "1988-09-09"
    up = member.get("/api/v1/birthdays").json()["upcoming"]
    first = up[0]
    assert first["days_until"] == 3 and first["turning"] == 40
    assert first["google_calendar_url"].startswith("https://calendar.google.com/calendar/render?action=TEMPLATE")
    assert "RRULE%3AFREQ%3DYEARLY" in first["google_calendar_url"]
    # Members cannot change someone else's birthday, but can set their own.
    assert member.patch(f"/api/v1/users/{me['id']}", json={"date_of_birth": "1970-01-01"}).status_code == 403
    assert member.patch("/api/v1/auth/me", json={"date_of_birth": "1985-07-07"}).json()["date_of_birth"] == "1985-07-07"


def test_reminders_seven_days_ahead_once_and_not_to_the_birthday_person(client):
    from app.workers.runner import birthday_reminders

    admin = client.super_admin()
    soon = client.make_user(admin, "soonbday")
    later = client.make_user(admin, "laterbday")
    users = {u["user_id"]: u["id"] for u in admin.get("/api/v1/users").json()}
    admin.patch(f"/api/v1/users/{users['soonbday']}", json={"date_of_birth": _dob_in(7, 30).isoformat()})
    admin.patch(f"/api/v1/users/{users['laterbday']}", json={"date_of_birth": _dob_in(8, 30).isoformat()})

    client.call(birthday_reminders)
    client.call(birthday_reminders)  # running again must not duplicate

    def bday(api):
        return [n for n in api.get("/api/v1/notifications").json()["items"] if n["type"] == "birthday"]

    got = bday(admin)
    assert len(got) == 1 and "Soonbday User" in got[0]["title"] and "in 7 days" in got[0]["title"]
    assert len(bday(later)) == 1
    assert bday(soon) == []  # no reminder about your own birthday


def test_admin_sets_optional_relationship(client):
    admin = client.super_admin()
    member = client.make_user(admin, "papa")
    pk = next(u["id"] for u in admin.get("/api/v1/users").json() if u["user_id"] == "papa")
    r = admin.patch(f"/api/v1/users/{pk}", json={"relationship": "  father  "})
    assert r.status_code == 200 and r.json()["relationship"] == "Father"
    assert admin.patch(f"/api/v1/users/{pk}", json={"relationship": "Uncle"}).status_code == 422
    # Only admins set it: members cannot change their own relationship through their profile.
    member.patch("/api/v1/auth/me", json={"relationship": "Boss"})
    assert member.get("/api/v1/auth/me").json()["relationship"] == "Father"
    up = member.get("/api/v1/birthdays").json()["upcoming"]
    assert any(b["relationship"] == "Father" for b in up)
    assert admin.patch(f"/api/v1/users/{pk}", json={"relationship": ""}).json()["relationship"] is None


def test_family_call_links_numbers_and_admin_links(client):
    admin = client.super_admin()
    member = client.make_user(admin, "famcall")
    mid = next(u["id"] for u in admin.get("/api/v1/users").json() if u["user_id"] == "famcall")
    # A 10-digit Indian number gets +91; bad numbers are refused; admins can set a member's number.
    assert member.patch("/api/v1/auth/me", json={"phone": "98765 43210"}).json()["phone"] == "+919876543210"
    assert member.patch("/api/v1/auth/me", json={"phone": "12ab"}).status_code == 422
    assert admin.patch(f"/api/v1/users/{mid}", json={"phone": "+44 7700 900123"}).json()["phone"] == "+447700900123"
    f = admin.get("/api/v1/family").json()
    m = next(x for x in f["members"] if x["id"] == mid)
    assert m["tel_url"] == "tel:+447700900123" and m["whatsapp_url"] == "https://wa.me/447700900123"
    # The private video room is created automatically and stays the same.
    room = f["links"]["video_call_url"]
    assert room.startswith("https://meet.jit.si/Family") and member.get("/api/v1/family").json()["links"]["video_call_url"] == room
    assert f["links"]["new_meet_url"] == "https://meet.google.com/new"
    # Only admins set the WhatsApp group / Meet links; links are checked.
    assert member.put("/api/v1/family/links", json={"whatsapp_group_url": "https://chat.whatsapp.com/AbC123"}).status_code == 403
    assert admin.put("/api/v1/family/links", json={"whatsapp_group_url": "https://evil.example/x"}).status_code == 422
    r = admin.put("/api/v1/family/links", json={"whatsapp_group_url": "https://chat.whatsapp.com/AbC123",
                                                 "meet_url": "https://meet.google.com/abc-defg-hij"}).json()
    assert r["whatsapp_group_url"] == "https://chat.whatsapp.com/AbC123" and r["meet_url"].endswith("abc-defg-hij")
    assert admin.put("/api/v1/family/links", json={"new_video_room": True}).json()["video_call_url"] != room
    # Numbers are encrypted at rest.
    stored = client.call(_raw_phone, mid)
    assert stored.startswith("v1:") and "7700" not in stored
    # Bound to its owner: the same ciphertext does not decrypt as another user's number.
    import pytest

    from app.core.crypto import DecryptionError, decrypt
    from app.models.user import phone_context

    assert decrypt(stored, aad=phone_context(mid)) == "+447700900123"
    with pytest.raises(DecryptionError):
        decrypt(stored, aad=phone_context(mid + 1))


async def _raw_phone(user_pk):
    from sqlalchemy import text

    from app.database.session import SessionLocal

    async with SessionLocal() as db:
        return await db.scalar(text("SELECT phone FROM users WHERE id = :i"), {"i": user_pk})


def test_conference_call_everyone_by_default_and_choices(client):
    admin = client.super_admin()
    a = client.make_user(admin, "confa")
    b = client.make_user(admin, "confb")
    ids = {u["user_id"]: u["id"] for u in admin.get("/api/v1/users").json()}

    def calls(api):
        return [n for n in api.get("/api/v1/notifications").json()["items"] if n["type"] == "call"]

    # Default: everyone else in the household is invited to a fresh private room.
    r = admin.post("/api/v1/family/conference", json={}).json()
    assert r["url"].startswith("https://meet.jit.si/FamilyCall") and len(r["invited"]) == 2
    assert calls(a)[0]["link"] == r["url"] and calls(b)
    # Only the chosen people; voice-only starts with cameras off; any member can start a call.
    r2 = a.post("/api/v1/family/conference", json={"member_ids": [ids["confb"]], "audio_only": True}).json()
    assert r2["invited"] == ["Confb User"] and r2["url"].endswith("#config.startWithVideoMuted=true")
    assert len(calls(b)) == 2 and len(calls(admin)) == 0
    # WhatsApp group / Meet need their links saved by an admin first.
    assert admin.post("/api/v1/family/conference", json={"method": "whatsapp"}).status_code == 422
    admin.put("/api/v1/family/links", json={"whatsapp_group_url": "https://chat.whatsapp.com/Grp1"})
    r3 = admin.post("/api/v1/family/conference", json={"method": "whatsapp"}).json()
    assert r3["url"] == "https://chat.whatsapp.com/Grp1" and "WhatsApp" in calls(a)[0]["title"]
    assert admin.post("/api/v1/family/conference", json={"member_ids": [999999]}).status_code == 422


async def _raw_whatsapp(user_pk):
    from sqlalchemy import text

    from app.database.session import SessionLocal

    async with SessionLocal() as db:
        return await db.scalar(text("SELECT whatsapp FROM users WHERE id = :i"), {"i": user_pk})


def test_whatsapp_same_as_phone_or_a_different_number(client):
    admin = client.super_admin()
    member = client.make_user(admin, "wauser")
    mid = next(u["id"] for u in admin.get("/api/v1/users").json() if u["user_id"] == "wauser")

    def links():
        return next(x for x in member.get("/api/v1/family").json()["members"] if x["id"] == mid)

    # Default: WhatsApp uses the mobile number.
    me = member.patch("/api/v1/auth/me", json={"phone": "98765 43210"}).json()
    assert me["whatsapp_same_as_phone"] is True and me["whatsapp"] is None
    m = links()
    assert m["tel_url"] == "tel:+919876543210" and m["whatsapp_url"] == "https://wa.me/919876543210"

    # A different WhatsApp number: calls still use the mobile number.
    me = member.patch("/api/v1/auth/me", json={"whatsapp_same_as_phone": False, "whatsapp": "91234 56789"}).json()
    assert me["whatsapp_same_as_phone"] is False and me["whatsapp"] == "+919123456789"
    m = links()
    assert m["tel_url"] == "tel:+919876543210" and m["whatsapp_url"] == "https://wa.me/919123456789"
    assert m["whatsapp"] == "+919123456789" and m["phone"] == "+919876543210"
    # Saving the profile again without touching WhatsApp keeps the different number.
    assert member.patch("/api/v1/auth/me", json={"full_name": "Wa User"}).json()["whatsapp"] == "+919123456789"

    # Encrypted at rest and bound to its owner.
    stored = client.call(_raw_whatsapp, mid)
    assert stored.startswith("v1:") and "91234" not in stored

    # Validation: a bad number, or "different" with no number, is refused and changes nothing.
    r = member.patch("/api/v1/auth/me", json={"whatsapp_same_as_phone": False, "whatsapp": "12ab"})
    assert r.status_code == 422 and r.json()["error"]["details"] == [{"field": "whatsapp"}]
    r = member.patch("/api/v1/auth/me", json={"whatsapp_same_as_phone": False, "whatsapp": ""})
    assert r.status_code == 422 and "WhatsApp" in r.json()["error"]["message"]
    assert links()["whatsapp"] == "+919123456789"

    # Entering the mobile number itself as the "different" number is stored as "same as mobile".
    me = member.patch("/api/v1/auth/me", json={"whatsapp_same_as_phone": False, "whatsapp": "+91 98765 43210"}).json()
    assert me["whatsapp_same_as_phone"] is True and client.call(_raw_whatsapp, mid) is None

    # Admins can set it for a member; switching back to "same" clears the separate number.
    u = admin.patch(f"/api/v1/users/{mid}", json={"whatsapp_same_as_phone": False, "whatsapp": "+44 7700 900123"}).json()
    assert u["whatsapp"] == "+447700900123" and links()["whatsapp_url"] == "https://wa.me/447700900123"
    u = admin.patch(f"/api/v1/users/{mid}", json={"whatsapp_same_as_phone": True}).json()
    assert u["whatsapp_same_as_phone"] is True and links()["whatsapp_url"] == "https://wa.me/919876543210"

    # WhatsApp only (no mobile number): no Call button, WhatsApp still works, not listed as missing.
    member.patch("/api/v1/auth/me", json={"phone": "", "whatsapp_same_as_phone": False, "whatsapp": "91234 56789"})
    m = links()
    assert m["tel_url"] is None and m["whatsapp_url"] == "https://wa.me/919123456789"
    assert "Wa User" not in admin.get("/api/v1/family").json()["missing_phone"]

    # Another member cannot change someone else's numbers.
    other = client.make_user(admin, "wanosy")
    assert other.patch(f"/api/v1/users/{mid}", json={"whatsapp_same_as_phone": True}).status_code in (403, 404)


def test_whatsapp_invite_per_person_and_birthday_wish(client):
    from urllib.parse import parse_qs, urlsplit

    from app.core.timeutils import today

    admin = client.super_admin()
    a = client.make_user(admin, "inva")
    client.make_user(admin, "invb")
    ids = {u["user_id"]: u["id"] for u in admin.get("/api/v1/users").json()}
    a.patch("/api/v1/auth/me", json={"phone": "98765 43210", "whatsapp_same_as_phone": False, "whatsapp": "91234 56789"})

    r = admin.post("/api/v1/family/conference", json={"member_ids": [ids["inva"], ids["invb"]]}).json()
    inv = {i["id"]: i for i in r["invites"]}
    # Uses the WhatsApp number (not the mobile number), with the invite typed in.
    url = urlsplit(inv[ids["inva"]]["whatsapp_url"])
    assert url.netloc == "wa.me" and url.path == "/919123456789"
    assert parse_qs(url.query)["text"] == [r["share_text"]] and r["url"] in r["share_text"]
    # No number: no WhatsApp button (the in-app notification still goes out).
    assert inv[ids["invb"]]["whatsapp_url"] is None and "Invb User" in r["invited"]

    # Birthday wish button only on the day, to the person's WhatsApp number.
    t = today()
    admin.patch(f"/api/v1/users/{ids['inva']}", json={"date_of_birth": t.replace(year=t.year - 30).isoformat()
                                                      if not (t.month == 2 and t.day == 29) else "1996-02-29"})
    b = {x["user_pk"]: x for x in admin.get("/api/v1/birthdays").json()["upcoming"]}
    wish = urlsplit(b[ids["inva"]]["wish_whatsapp_url"])
    assert wish.path == "/919123456789" and "Happy birthday, Inva" in parse_qs(wish.query)["text"][0]
    assert b[ids["invb"]]["wish_whatsapp_url"] is None  # not their birthday (and no number)
