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
