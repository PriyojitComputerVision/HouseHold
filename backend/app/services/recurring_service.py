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
from app.core.timeutils import today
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


def to_out(r: RecurringExpense) -> dict:
    return {
        "id": r.id, "description": r.description, "amount": r.amount, "currency": r.currency,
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
    for k, v in data.items():
        setattr(r, k, v)
    if "start_date" in data and r.last_generated_date is None:
        r.next_due_date = r.start_date
    audit_service.log(db, "recurring.update", actor=ctx.user, entity_type="recurring", entity_id=r.id, ip=ip,
                      details={k: str(v) for k, v in data.items()})
    await db.commit()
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
                data = ExpenseCreate(description=rule.description, amount=Decimal(rule.amount), currency=rule.currency,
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
            out.append({"rule_id": r.id, "description": r.description, "amount": r.amount, "due_date": d,
                        "category_name": r.category.name if r.category else "", "frequency": r.frequency,
                        "auto_create": r.auto_create})
    return sorted(out, key=lambda x: x["due_date"])
