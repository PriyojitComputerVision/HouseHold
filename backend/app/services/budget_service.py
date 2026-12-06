"""Budgets: overall and per-category, carry-forward, utilisation, alerts and
percentage-based increase/decrease."""

from __future__ import annotations

import calendar
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound, ValidationFailed
from app.core.timeutils import add_months, month_bounds, month_label, today
from app.models import Budget, Expense
from app.repositories import user_repository as users
from app.services import abac_service, audit_service, category_service, notification_service
from app.services.abac_service import Resource
from app.services.rbac_service import AuthContext

DEFAULT_THRESHOLDS = [70, 85, 100]
TWO = Decimal("0.01")


def _key(y: int, m: int) -> int:
    return y * 12 + m


async def effective_budgets(db: AsyncSession, household_id: int, year: int, month: int) -> dict[int | None, Budget]:
    """Most recent budget at or before (year, month) for each scope (carry-forward)."""
    rows = await db.scalars(select(Budget).where(Budget.household_id == household_id,
                                                 (Budget.year * 12 + Budget.month) <= _key(year, month))
                            .order_by(Budget.year, Budget.month))
    out: dict[int | None, Budget] = {}
    for b in rows.unique():
        out[b.category_id] = b  # later rows overwrite earlier ones
    return {k: v for k, v in out.items() if v.amount > 0 or v.year * 12 + v.month == _key(year, month)}


async def spent_by_category(db: AsyncSession, household_id: int, year: int, month: int) -> dict[int, Decimal]:
    start, end = month_bounds(year, month)
    rows = await db.execute(select(Expense.category_id, func.sum(Expense.amount)).where(
        Expense.household_id == household_id, Expense.deleted_at.is_(None),
        Expense.expense_date.between(start, end)).group_by(Expense.category_id))
    return {cid: Decimal(total or 0) for cid, total in rows}


def _pct(part: Decimal, whole: Decimal) -> float | None:
    if not whole:
        return None
    return float((part / whole * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _entry(scope_name: str, b: Budget | None, spent: Decimal, year: int, month: int, category_id: int | None) -> dict:
    amount = b.amount if b else None
    util = _pct(spent, amount) if amount else None
    thresholds = (b.alert_thresholds if b else None) or DEFAULT_THRESHOLDS
    crossed = [t for t in thresholds if util is not None and util >= t]
    level = "ok"
    if crossed:
        level = "over" if max(crossed) >= 100 else ("danger" if max(crossed) >= 85 else "warning")
    return {
        "category_id": category_id, "name": scope_name, "budget": amount, "spent": spent,
        "remaining": (amount - spent) if amount is not None else None, "utilization_pct": util,
        "thresholds": thresholds, "crossed_thresholds": crossed, "level": level,
        "budget_id": b.id if b else None,
        "inherited_from": (month_label(b.year, b.month) if b and (b.year, b.month) != (year, month) else None),
    }


async def status(db: AsyncSession, household_id: int, year: int, month: int) -> dict:
    budgets = await effective_budgets(db, household_id, year, month)
    spent = await spent_by_category(db, household_id, year, month)
    total_spent = sum(spent.values(), Decimal(0))
    cats = {c.id: c for c in await category_service.list_categories(db, household_id, include_inactive=True)}
    overall = _entry("Overall household budget", budgets.get(None), total_spent, year, month, None)
    # Run-rate projection for the current month (actual so far scaled to the full month).
    t = today()
    days_in_month = calendar.monthrange(year, month)[1]
    if (year, month) == (t.year, t.month):
        elapsed = t.day
        projected = (total_spent / elapsed * days_in_month).quantize(TWO) if elapsed else total_spent
    elif _key(year, month) < _key(t.year, t.month):
        elapsed, projected = days_in_month, total_spent
    else:
        elapsed, projected = 0, None
    overall.update({"days_elapsed": elapsed, "days_in_month": days_in_month, "run_rate_projection": projected})
    categories = []
    for cid, cat in cats.items():
        b = budgets.get(cid)
        s = spent.get(cid, Decimal(0))
        if b is None and s == 0:
            continue
        if not cat.is_active and b is None and s == 0:
            continue
        e = _entry(cat.name, b, s, year, month, cid)
        e.update({"icon": cat.icon, "color": cat.color})
        categories.append(e)
    categories.sort(key=lambda e: (e["budget"] is None, -(e["utilization_pct"] or 0), -e["spent"]))
    return {"year": year, "month": month, "label": month_label(year, month), "overall": overall,
            "categories": categories}


async def history(db: AsyncSession, household_id: int, months: int = 12) -> list[dict]:
    t = today()
    out = []
    for i in range(months - 1, -1, -1):
        y, m = add_months(t.year, t.month, -i)
        b = (await effective_budgets(db, household_id, y, m)).get(None)
        spent = sum((await spent_by_category(db, household_id, y, m)).values(), Decimal(0))
        out.append({"year": y, "month": m, "label": month_label(y, m), "budget": b.amount if b else None,
                    "spent": spent, "utilization_pct": _pct(spent, b.amount) if b and b.amount else None})
    return out


def _check(ctx: AuthContext) -> None:
    abac_service.authorize(ctx, Resource(type="budget", household_id=ctx.household_id), "manage")


def _thresholds(v: list[int] | None) -> list[int]:
    if not v:
        return DEFAULT_THRESHOLDS
    vals = sorted({int(x) for x in v})
    if any(x < 1 or x > 200 for x in vals) or len(vals) > 6:
        raise ValidationFailed("Alert thresholds must be between 1% and 200% (max 6).")
    return vals


async def upsert(db: AsyncSession, ctx: AuthContext, *, year: int, month: int, category_id: int | None, amount: Decimal,
                 alert_thresholds: list[int] | None, ip: str = "") -> Budget:
    _check(ctx)
    if amount < 0:
        raise ValidationFailed("Budget cannot be negative.")
    if category_id is not None:
        await category_service.get(db, ctx.household_id, category_id)
    b = await db.scalar(select(Budget).where(Budget.household_id == ctx.household_id, Budget.year == year,
                                             Budget.month == month, Budget.category_id.is_(category_id)
                                             if category_id is None else Budget.category_id == category_id))
    if b is None:
        b = Budget(household_id=ctx.household_id, year=year, month=month, category_id=category_id,
                   created_by_id=ctx.user.id, amount=amount, alert_thresholds=_thresholds(alert_thresholds))
        db.add(b)
    else:
        b.amount = amount
        b.alert_thresholds = _thresholds(alert_thresholds or b.alert_thresholds)
    await db.flush()
    audit_service.log(db, "budget.set", actor=ctx.user, entity_type="budget", entity_id=b.id, ip=ip,
                      details={"year": year, "month": month, "category_id": category_id, "amount": str(amount)})
    await db.commit()
    await db.refresh(b)
    return b


async def adjust_by_percent(db: AsyncSession, ctx: AuthContext, *, year: int, month: int, percent: Decimal,
                            category_id: int | None, all_scopes: bool, ip: str = "") -> dict:
    """Increase (+) or decrease (-) budgets by a percentage for the given month.
    Carried-forward budgets are materialised for that month so earlier months are unchanged."""
    _check(ctx)
    if percent <= -100 or percent > 500:
        raise ValidationFailed("Percentage must be between -99% and +500%.")
    budgets = await effective_budgets(db, ctx.household_id, year, month)
    scopes = list(budgets.keys()) if all_scopes else [category_id]
    factor = (Decimal(100) + percent) / Decimal(100)
    changed = []
    for scope in scopes:
        src = budgets.get(scope)
        if src is None:
            if not all_scopes:
                raise NotFound("No budget exists for this scope yet. Set one first.")
            continue
        new_amount = (src.amount * factor).quantize(TWO, rounding=ROUND_HALF_UP)
        b = await db.scalar(select(Budget).where(Budget.household_id == ctx.household_id, Budget.year == year,
                                                 Budget.month == month,
                                                 Budget.category_id.is_(None) if scope is None else Budget.category_id == scope))
        if b is None:
            b = Budget(household_id=ctx.household_id, year=year, month=month, category_id=scope, amount=new_amount,
                       alert_thresholds=src.alert_thresholds, created_by_id=ctx.user.id)
            db.add(b)
        else:
            b.amount = new_amount
        changed.append({"category_id": scope, "from": src.amount, "to": new_amount})
    audit_service.log(db, "budget.adjust_percent", actor=ctx.user, ip=ip,
                      details={"year": year, "month": month, "percent": str(percent), "scopes": len(changed)})
    await db.commit()
    return {"percent": percent, "changed": changed}


async def delete(db: AsyncSession, ctx: AuthContext, budget_id: int, ip: str = "") -> None:
    _check(ctx)
    b = await db.get(Budget, budget_id)
    if b is None or b.household_id != ctx.household_id:
        raise NotFound("Budget not found.")
    await db.delete(b)
    audit_service.log(db, "budget.delete", actor=ctx.user, entity_type="budget", entity_id=budget_id, ip=ip)
    await db.commit()


async def copy_previous(db: AsyncSession, ctx: AuthContext, year: int, month: int, ip: str = "") -> int:
    _check(ctx)
    py, pm = add_months(year, month, -1)
    prev = await effective_budgets(db, ctx.household_id, py, pm)
    count = 0
    for scope, src in prev.items():
        exists = await db.scalar(select(Budget.id).where(
            Budget.household_id == ctx.household_id, Budget.year == year, Budget.month == month,
            Budget.category_id.is_(None) if scope is None else Budget.category_id == scope))
        if not exists:
            db.add(Budget(household_id=ctx.household_id, year=year, month=month, category_id=scope, amount=src.amount,
                          alert_thresholds=src.alert_thresholds, created_by_id=ctx.user.id))
            count += 1
    audit_service.log(db, "budget.copy_previous", actor=ctx.user, ip=ip, details={"year": year, "month": month})
    await db.commit()
    return count


async def check_alerts(db: AsyncSession, household_id: int, year: int, month: int) -> None:
    """Notify household members once per threshold crossing (deduplicated)."""
    st = await status(db, household_id, year, month)
    entries = [st["overall"], *st["categories"]]
    members = await users.household_users(db, household_id, active_only=True)
    for e in entries:
        if not e["crossed_thresholds"]:
            continue
        t = max(e["crossed_thresholds"])
        scope = e["category_id"] or "all"
        title = (f"{e['name']}: {e['utilization_pct']}% of budget used" if t < 100
                 else f"{e['name']}: budget exceeded ({e['utilization_pct']}%)")
        msg = f"Spent ₹{e['spent']:,.2f} of ₹{e['budget']:,.2f} in {month_label(year, month)}."
        for u in members:
            await notification_service.notify(db, u.id, "budget.alert", title, msg, household_id=household_id,
                                              link=f"/budgets.html?month={year}-{month:02d}",
                                              dedupe_key=f"budget:{year}-{month}:{scope}:{t}")
