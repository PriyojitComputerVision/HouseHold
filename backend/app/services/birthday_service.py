"""Birthdays: upcoming list, Google Calendar links and reminders 7 days ahead (IST dates).

Reminders go to everyone else in the household (not the person having the birthday), once per
birthday. The worker checks every hour, so if the server was asleep on the exact day the reminder
still arrives on the next check within the 7-day window.
"""

from __future__ import annotations

from datetime import date, timedelta
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutils import today
from app.models import Household, User
from app.models.enums import UserStatus
from app.repositories import user_repository as users
from app.services import notification_service

REMIND_DAYS = 7


def birthday_in(dob: date, year: int) -> date:
    """The birthday in a given year (29 Feb is celebrated on 28 Feb in other years)."""
    try:
        return dob.replace(year=year)
    except ValueError:
        return date(year, 2, 28)


def next_birthday(dob: date, on: date) -> date:
    nb = birthday_in(dob, on.year)
    return nb if nb >= on else birthday_in(dob, on.year + 1)


def age_on(dob: date, on: date) -> int:
    return on.year - dob.year - ((on.month, on.day) < (dob.month, dob.day))


def google_calendar_url(name: str, dob: date) -> str:
    """A yearly all-day event, opened pre-filled in Google Calendar (the person just clicks Save)."""
    first = next_birthday(dob, today())
    return "https://calendar.google.com/calendar/render?" + urlencode({
        "action": "TEMPLATE",
        "text": f"🎂 {name}'s birthday",
        "dates": f"{first:%Y%m%d}/{first + timedelta(days=1):%Y%m%d}",
        "recur": "RRULE:FREQ=YEARLY",
        "details": f"{name}'s birthday ({dob:%d %B}). Added from Household Expenses.",
    })


def entry(u: User, on: date) -> dict:
    nb = next_birthday(u.date_of_birth, on)
    return {
        "user_pk": u.id, "name": u.full_name, "relationship": u.relationship_label,
        "date_of_birth": u.date_of_birth.isoformat(), "birthday": f"{u.date_of_birth:%d %B}",
        "next_birthday": nb.isoformat(), "days_until": (nb - on).days, "turning": age_on(u.date_of_birth, nb),
        "google_calendar_url": google_calendar_url(u.full_name, u.date_of_birth),
        # On the day: open the birthday person's WhatsApp chat with a wish typed in.
        "wish_whatsapp_url": _wish_url(u) if nb == on else None,
    }


def _wish_url(u: User) -> str | None:
    from app.services.family_service import whatsapp_message_url

    first_name = u.full_name.split()[0]
    return whatsapp_message_url(u.whatsapp, f"Happy birthday, {first_name}! 🎂🎉 Wishing you a wonderful year ahead.")


async def upcoming(db: AsyncSession, household_id: int, within_days: int = 366) -> dict:
    t = today()
    people = await users.household_users(db, household_id, active_only=True)
    known = sorted((entry(u, t) for u in people if u.date_of_birth), key=lambda e: e["days_until"])
    return {"today": t.isoformat(),
            "upcoming": [e for e in known if e["days_until"] <= within_days],
            "missing": [{"user_pk": u.id, "name": u.full_name} for u in people if not u.date_of_birth]}


async def send_reminders(db: AsyncSession) -> int:
    """Notify household members about birthdays in the next 7 days (once per person per birthday)."""
    t = today()
    sent = 0
    for hid in await db.scalars(select(Household.id)):
        people = await users.household_users(db, hid, active_only=True)
        for person in people:
            if not person.date_of_birth:
                continue
            nb = next_birthday(person.date_of_birth, t)
            days = (nb - t).days
            if days > REMIND_DAYS:
                continue
            when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days"
            who = f"{person.full_name} ({person.relationship_label})" if person.relationship_label else person.full_name
            title = f"🎂 {who}'s birthday is {when} ({nb:%d %b})"
            message = (f"{person.full_name} turns {age_on(person.date_of_birth, nb)} on {nb:%A, %d %B}. "
                       "Open Home to add it to Google Calendar.")
            for other in people:
                if other.id == person.id or other.status != UserStatus.ACTIVE:
                    continue
                before = len(db.new)
                await notification_service.notify(db, other.id, "birthday", title, message, household_id=hid,
                                                  link="/dashboard.html#birthdays",
                                                  dedupe_key=f"birthday:{person.id}:{nb.isoformat()}")
                sent += len(db.new) - before
    await db.commit()
    return sent
