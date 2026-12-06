"""Recurring expense rules and duplicate-free generation of due entries."""

from __future__ import annotations

import calendar
import logging
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound, ValidationFailed
from app.core.timeutils import today, utcnow
from app.models import Expense, RecurringExpense, User
from app.models.enums import Frequency
from app.repositories import user_repository as users
from app.schemas.expense import ExpenseCreate
from app.services import abac_service, audit_service, category_service, expense_service, permission_service
from app.services.abac_service import Resource
from app.services.rbac_service import AuthContext

log = logging.getLogger("app.recurring")
MAX_CATCH_UP = 400  # safety limit per rule per run


def _add_months(d: date, months: int, anchor_day: int) -> date:
    idx = d.year * 12 + d.month - 1 + months
    y, m = idx // 12, idx % 12 + 1
    return date(y, m, min(anchor_day, calendar.monthrange(y, m)[1]))


def next_occurrence(d: date, frequency: str, anchor_day: int) -> date:
    match frequency:
        case Frequency.DAILY:
            return d + timedelta(days=1)
        case Frequency.WEEKLY:
            return d + timedelta(weeks=1)
        case Frequency.MONTHLY:
            return _add_months(d, 1, anchor_day)
        case Frequency.QUARTERLY:
            return _add_months(d, 3, anchor_day)
        case Frequency.YEARLY:
            return _add_months(d, 12, anchor_day)
    raise ValueError(f"Unknown frequency {frequency}")


def upcoming_dates(rule: RecurringExpense, until: date, limit: int = 12) -> list[date]:
    out, d = [], rule.next_due_date
    while d <= until and len(out) < limit:
        if rule.end_date and d > rule.end_date:
            break
        out.append(d)
        d = next_occurrence(d, rule.frequency, rule.start_date.day)
    return out


# ------------------------------------------------------------------ amount changes over time
def history(r: RecurringExpense) -> list[dict]:
    """[{from: date, amount: Decimal}] oldest first; one entry (the amount since the start) when never changed."""
    if not r.amount_history:
        return [{"from": r.start_date, "amount": Decimal(r.amount)}]
    out = [{"from": date.fromisoformat(x["from"]), "amount": Decimal(x["amount"])} for x in r.amount_history]
    return sorted(out, key=lambda x: x["from"])


def amount_on(r: RecurringExpense, d: date) -> Decimal:
    """The amount in effect on ``d`` (before the first change: the first amount)."""
    h = history(r)
    current = h[0]["amount"]
    for x in h:
        if x["from"] <= d:
            current = x["amount"]
    return current


def _store_history(r: RecurringExpense, h: list[dict]) -> None:
    h = sorted(h, key=lambda x: x["from"])
    r.amount_history = [{"from": x["from"].isoformat(), "amount": str(x["amount"])} for x in h] if len(h) > 1 else None
    r.amount = amount_on(r, today()) if len(h) > 1 else h[0]["amount"]


async def change_amount(db: AsyncSession, ctx: AuthContext, rule_id: int, *, effective_from: date, amount: Decimal,
                        update_added: bool, ip: str = "") -> RecurringExpense:
    """New amount from a date (rent increase, new EMI, salary raise). Earlier payments keep the old amount;
    with ``update_added`` the expenses already added on or after that date get the new amount too."""
    _check_manage(ctx)
    r = await get(db, ctx, rule_id)
    if effective_from < r.start_date:
        raise ValidationFailed("The new amount cannot start before the first date. Change the first date instead.")
    h = [x for x in history(r) if x["from"] != effective_from]
    h.append({"from": effective_from, "amount": amount})
    _store_history(r, h)
    changed = 0
    if update_added:
        added = await db.scalars(select(Expense).where(Expense.recurring_expense_id == r.id, Expense.deleted_at.is_(None),
                                                       Expense.occurrence_date >= effective_from))
        for e in added:
            new = amount_on(r, e.occurrence_date)
            if e.amount != new:
                e.amount = new
                changed += 1
    audit_service.log(db, "recurring.amount_change", actor=ctx.user, entity_type="recurring", entity_id=r.id, ip=ip,
                      details={"from": effective_from.isoformat(), "amount": str(amount), "updated_expenses": changed})
    await db.commit()
    await db.refresh(r)
    return r


async def remove_amount_change(db: AsyncSession, ctx: AuthContext, rule_id: int, effective_from: date,
                               ip: str = "") -> RecurringExpense:
    _check_manage(ctx)
    r = await get(db, ctx, rule_id)
    h = history(r)
    if len(h) < 2 or effective_from == h[0]["from"] or all(x["from"] != effective_from for x in h):
        raise ValidationFailed("That amount change was not found (the first amount cannot be removed).")
    _store_history(r, [x for x in h if x["from"] != effective_from])
    audit_service.log(db, "recurring.amount_change_remove", actor=ctx.user, entity_type="recurring", entity_id=r.id,
                      ip=ip, details={"from": effective_from.isoformat()})
    await db.commit()
    await db.refresh(r)
    return r


def occurrences(r: RecurringExpense, until: date, limit: int = 5000) -> list[date]:
    """Every scheduled date from the first date up to ``until`` (and the last date, if any)."""
    end = min(until, r.end_date) if r.end_date else until
    out, d = [], r.start_date
    while d <= end and len(out) < limit:
        out.append(d)
        d = next_occurrence(d, r.frequency, r.start_date.day)
    return out


def _starts_part_way(start: date, frequency: str) -> bool:
    """A first year counts as partial when payments begin after January (daily/weekly: after the first week)."""
    if frequency in ("DAILY", "WEEKLY"):
        return start > date(start.year, 1, 7)
    return start.month > 1


async def yearly(db: AsyncSession, household_id: int, inflation: float | None = None) -> dict:
    """Recurring cost per calendar year (scheduled amounts, with every amount change) and the change on the
    year before; with ``inflation`` also the change after removing inflation (in today's money)."""
    from app.services.finance_settings import real_change_pct

    t = today()
    last_year = t.year
    rules = []
    for r in await list_rules(db, household_id):
        stop = date(last_year, 12, 31)
        if not r.is_active:  # paused or stopped: count what was actually due until it stopped
            if r.last_generated_date is None:
                continue
            stop = r.last_generated_date
        by_year: dict[int, Decimal] = {}
        for d in occurrences(r, stop):
            by_year[d.year] = by_year.get(d.year, Decimal(0)) + amount_on(r, d)
        if by_year:
            rules.append({"id": r.id, "description": r.description, "frequency": r.frequency, "by_year": by_year,
                          "start": r.start_date,
                          "changes": [{"from": x["from"], "amount": x["amount"]} for x in history(r)]})
    years = sorted({y for x in rules for y in x["by_year"]})
    out_years = []
    prev = None
    for y in years:
        total = sum((x["by_year"].get(y, Decimal(0)) for x in rules), Decimal(0))
        row = {"year": y, "total": total, "planned": y == t.year, "change_pct": None, "real_change_pct": None,
               "partial_start": any(x["start"].year == y and _starts_part_way(x["start"], x["frequency"]) for x in rules)}
        if prev:
            row["after_partial_year"] = out_years[-1]["partial_start"]
            row["change_pct"] = round(float((total - prev) / prev * 100), 1)
            if inflation is not None:
                row["real_change_pct"] = round(real_change_pct(row["change_pct"], inflation), 1)
        out_years.append(row)
        prev = total or None
    first_full = next((x for x in out_years if not x["partial_start"]), None)
    last_full = next((x for x in reversed(out_years) if not x["planned"]), None)
    summary = None
    if first_full and last_full and last_full["year"] > first_full["year"] and first_full["total"]:
        n = last_full["year"] - first_full["year"]
        grow = float(last_full["total"] / first_full["total"])
        summary = {"from_year": first_full["year"], "to_year": last_full["year"],
                   "change_pct": round((grow - 1) * 100, 1), "yearly_avg_pct": round((grow ** (1 / n) - 1) * 100, 1)}
        if inflation is not None:
            summary["real_yearly_avg_pct"] = round(real_change_pct(summary["yearly_avg_pct"], inflation), 1)
    return {"years": out_years, "inflation_pct": inflation, "overall": summary,
            "rules": [{**x, "by_year": [{"year": y, "amount": a} for y, a in sorted(x["by_year"].items())]} for x in rules],
            "note": "Scheduled amounts for each year, using every amount change from its start date. "
                    f"{t.year} includes payments still to come this year."}


def _pct(new: Decimal, old: Decimal) -> float | None:
    return round(float((new - old) / old * 100), 1) if old else None


def amount_periods(r: RecurringExpense) -> list[dict]:
    """Each amount with when it applied (until the day before the next change) and the change on the one before."""
    h = history(r)
    out = []
    for i, x in enumerate(h):
        until = h[i + 1]["from"] - timedelta(days=1) if i + 1 < len(h) else r.end_date
        out.append({"from": x["from"], "until": until, "amount": x["amount"],
                    "change_pct": _pct(x["amount"], h[i - 1]["amount"]) if i else None,
                    "change_amount": x["amount"] - h[i - 1]["amount"] if i else None,
                    "upcoming": x["from"] > today()})
    return out


def overall(r: RecurringExpense) -> dict:
    """From the first date until today: first vs current amount, average yearly growth and total paid."""
    t = today()
    h = history(r)
    first, now = h[0]["amount"], amount_on(r, t)
    years = max((t - r.start_date).days / 365.25, 0)
    yearly = (round(((float(now) / float(first)) ** (1 / years) - 1) * 100, 1)
              if first and years >= 1 and now != first else (0.0 if now == first else None))
    stop = t if r.is_active else (r.last_generated_date or r.start_date - timedelta(days=1))
    dates = occurrences(r, stop)
    return {"since": r.start_date, "first_amount": first, "current_amount": now, "change_pct": _pct(now, first),
            "yearly_avg_pct": yearly, "years": round(years, 1), "payments": len(dates),
            "total_paid": sum((amount_on(r, d) for d in dates), Decimal(0))}


def to_out(r: RecurringExpense) -> dict:
    return {
        "id": r.id, "description": r.description, "amount": amount_on(r, today()), "currency": r.currency,
        "amount_history": amount_periods(r), "overall": overall(r),
        "category_id": r.category_id, "category_name": r.category.name if r.category else "",
        "category_icon": r.category.icon if r.category else "", "subcategory_id": r.subcategory_id,
        "payment_method": r.payment_method, "paid_by_id": r.paid_by_id, "frequency": r.frequency,
        "start_date": r.start_date, "end_date": r.end_date, "next_due_date": r.next_due_date,
        "last_generated_date": r.last_generated_date, "auto_create": r.auto_create, "is_active": r.is_active,
        "tags": r.tags,
    }


async def list_rules(db: AsyncSession, household_id: int) -> list[RecurringExpense]:
    return list((await db.scalars(select(RecurringExpense).where(RecurringExpense.household_id == household_id)
                                  .order_by(RecurringExpense.is_active.desc(), RecurringExpense.next_due_date))).unique())


async def get(db: AsyncSession, ctx: AuthContext, rule_id: int) -> RecurringExpense:
    r = await db.get(RecurringExpense, rule_id)
    if r is None or r.household_id != ctx.household_id:
        raise NotFound("Recurring expense not found.")
    return r


def _check_manage(ctx: AuthContext) -> None:
    abac_service.authorize(ctx, Resource(type="recurring", household_id=ctx.household_id), "manage")


async def create(db: AsyncSession, ctx: AuthContext, data: dict, ip: str = "") -> RecurringExpense:
    _check_manage(ctx)
    await category_service.validate_for_expense(db, ctx.household_id, data["category_id"], data.get("subcategory_id"))
    if data.get("end_date") and data["end_date"] < data["start_date"]:
        raise ValidationFailed("End date must be after the start date.")
    r = RecurringExpense(household_id=ctx.household_id, created_by_id=ctx.user.id, next_due_date=data["start_date"],
                         **data)
    db.add(r)
    await db.flush()
    audit_service.log(db, "recurring.create", actor=ctx.user, entity_type="recurring", entity_id=r.id, ip=ip,
                      details={"description": r.description, "amount": str(r.amount), "frequency": r.frequency})
    await db.commit()
    await db.refresh(r)
    return r


async def update(db: AsyncSession, ctx: AuthContext, rule_id: int, data: dict, ip: str = "") -> RecurringExpense:
    _check_manage(ctx)
    r = await get(db, ctx, rule_id)
    if "category_id" in data or "subcategory_id" in data:
        await category_service.validate_for_expense(db, ctx.household_id, data.get("category_id", r.category_id),
                                                    data.get("subcategory_id", r.subcategory_id))
    redo = data.pop("redo_added_expenses", False)
    if "amount" in data and r.amount_history:
        # With amount changes on record, a plain edit corrects the amount in effect today.
        h = history(r)
        current = max((x for x in h if x["from"] <= today()), key=lambda x: x["from"], default=h[0])
        current["amount"] = data.pop("amount")
        _store_history(r, h)
    if data.get("start_date") is None:
        data.pop("start_date", None)
    schedule_changed = any(k in data and data[k] != getattr(r, k) for k in ("start_date", "frequency"))
    for k, v in data.items():
        setattr(r, k, v)
    if r.end_date and r.end_date < r.start_date:
        raise ValidationFailed("End date must be after the first date.")
    removed = 0
    if redo:
        # Take back what this rule added (soft delete, unlinked so the new dates can be added again).
        added = list(await db.scalars(select(Expense).where(Expense.recurring_expense_id == r.id)))
        now = utcnow()
        for e in added:
            if e.deleted_at is None:
                e.deleted_at = now
                removed += 1
            e.recurring_expense_id = None
            e.occurrence_date = None
        r.last_generated_date = None
        r.next_due_date = r.start_date
    elif schedule_changed or r.last_generated_date is None:
        # Keep what was added; continue with the first new date after the last one added.
        d = r.start_date
        while r.last_generated_date and d <= r.last_generated_date:
            d = next_occurrence(d, r.frequency, r.start_date.day)
        r.next_due_date = d
    audit_service.log(db, "recurring.update", actor=ctx.user, entity_type="recurring", entity_id=r.id, ip=ip,
                      details={**{k: str(v) for k, v in data.items()}, **({"redo_removed": removed} if redo else {})})
    await db.commit()
    if redo and r.auto_create and r.is_active:
        await generate_due(db, household_id=r.household_id)
    await db.refresh(r)
    return r


async def delete(db: AsyncSession, ctx: AuthContext, rule_id: int, ip: str = "") -> None:
    _check_manage(ctx)
    r = await get(db, ctx, rule_id)
    r.is_active = False  # keep the rule so generated history stays linked
    audit_service.log(db, "recurring.deactivate", actor=ctx.user, entity_type="recurring", entity_id=r.id, ip=ip)
    await db.commit()


async def _system_context(db: AsyncSession, rule: RecurringExpense) -> AuthContext | None:
    actor: User | None = None
    for uid in (rule.created_by_id, rule.paid_by_id):
        if uid:
            u = await users.get(db, uid)
            if u and u.household_id == rule.household_id:
                actor = u
                break
    if actor is None:
        hh_users = await users.household_users(db, rule.household_id, active_only=True)
        actor = hh_users[0] if hh_users else None
    if actor is None:
        return None
    return AuthContext(user=actor, session=None, permissions=await permission_service.effective_permissions(db, actor))


async def generate_due(db: AsyncSession, household_id: int | None = None, up_to: date | None = None) -> int:
    """Create expenses for every due occurrence up to ``up_to`` (default: today in IST).
    A unique constraint on (recurring_expense_id, occurrence_date) guarantees no duplicates
    even if two workers run concurrently."""
    up_to = up_to or today()
    stmt = select(RecurringExpense).where(RecurringExpense.is_active.is_(True), RecurringExpense.auto_create.is_(True),
                                          RecurringExpense.next_due_date <= up_to)
    if household_id is not None:
        stmt = stmt.where(RecurringExpense.household_id == household_id)
    created = 0
    for rule in list((await db.scalars(stmt)).unique()):
        ctx = await _system_context(db, rule)
        if ctx is None:
            continue
        n = 0
        while rule.next_due_date <= up_to and n < MAX_CATCH_UP:
            occ = rule.next_due_date
            if rule.end_date and occ > rule.end_date:
                rule.is_active = False
                break
            exists = await db.scalar(select(Expense.id).where(Expense.recurring_expense_id == rule.id,
                                                              Expense.occurrence_date == occ))
            if not exists:
                data = ExpenseCreate(description=rule.description, amount=amount_on(rule, occ), currency=rule.currency,
                                     expense_date=occ, category_id=rule.category_id, subcategory_id=rule.subcategory_id,
                                     payment_method=rule.payment_method, paid_by_id=rule.paid_by_id,
                                     tags=rule.tags, allow_duplicate=True)
                try:
                    async with db.begin_nested():
                        await expense_service.create(db, ctx, data, recurring_id=rule.id, occurrence=occ,
                                                     notify=False, commit=False)
                    created += 1
                except IntegrityError:
                    log.warning("Recurring occurrence %s for rule %s already exists; skipped", occ, rule.id)
                except Exception as exc:  # category deactivated etc.
                    log.warning("Could not generate recurring expense %s for %s: %s", rule.id, occ, exc)
                    break
            rule.last_generated_date = occ
            rule.next_due_date = next_occurrence(occ, rule.frequency, rule.start_date.day)
            n += 1
        await db.commit()
    return created


async def upcoming(db: AsyncSession, household_id: int, days: int = 45) -> list[dict]:
    until = today() + timedelta(days=days)
    out = []
    for r in await list_rules(db, household_id):
        if not r.is_active:
            continue
        for d in upcoming_dates(r, until, limit=6):
            out.append({"rule_id": r.id, "description": r.description, "amount": amount_on(r, d), "due_date": d,
                        "category_name": r.category.name if r.category else "", "frequency": r.frequency,
                        "auto_create": r.auto_create})
    return sorted(out, key=lambda x: x["due_date"])
