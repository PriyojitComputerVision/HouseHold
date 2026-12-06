"""Dashboard and analytics aggregations computed from real expense records.

All "today"/"this month" logic uses the IST calendar date. Aggregation is done in
Python with Decimal so totals are exact.
"""

from __future__ import annotations

import calendar
import statistics
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutils import add_months, month_bounds, month_label, today
from app.models import Expense
from app.repositories import user_repository as users
from app.services import budget_service, category_service

ZERO = Decimal(0)
TWO = Decimal("0.01")


@dataclass
class Filters:
    year: int | None = None
    month: int | None = None
    date_from: date | None = None
    date_to: date | None = None
    category_ids: list[int] | None = None
    member_ids: list[int] | None = None
    payment_methods: list[str] | None = None


@dataclass
class Row:
    id: int
    d: date
    amount: Decimal
    category_id: int
    paid_by_id: int | None
    payment_method: str
    description: str


def pct(part: Decimal, whole: Decimal) -> float | None:
    if not whole:
        return None
    return float((Decimal(part) / Decimal(whole) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def change_pct(current: Decimal, previous: Decimal) -> float | None:
    if not previous:
        return None
    return float(((current - previous) / previous * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def describe(values: list[Decimal]) -> dict:
    """Sum, count, mean, median, min, max, standard deviation."""
    if not values:
        return {"sum": ZERO, "count": 0, "average": None, "median": None, "min": None, "max": None, "std_dev": None}
    total = sum(values, ZERO)
    return {
        "sum": total, "count": len(values), "average": (total / len(values)).quantize(TWO),
        "median": Decimal(statistics.median(values)).quantize(TWO), "min": min(values), "max": max(values),
        "std_dev": Decimal(statistics.pstdev(values)).quantize(TWO) if len(values) > 1 else ZERO,
    }


async def load_rows(db: AsyncSession, household_id: int, start: date | None, end: date | None,
                    f: Filters | None = None) -> list[Row]:
    stmt = select(Expense.id, Expense.expense_date, Expense.amount, Expense.category_id, Expense.paid_by_id,
                  Expense.payment_method, Expense.description).where(
        Expense.household_id == household_id, Expense.deleted_at.is_(None))
    if start:
        stmt = stmt.where(Expense.expense_date >= start)
    if end:
        stmt = stmt.where(Expense.expense_date <= end)
    if f:
        if f.category_ids:
            stmt = stmt.where(Expense.category_id.in_(f.category_ids))
        if f.member_ids:
            stmt = stmt.where(Expense.paid_by_id.in_(f.member_ids))
        if f.payment_methods:
            stmt = stmt.where(Expense.payment_method.in_(f.payment_methods))
    return [Row(*r) for r in (await db.execute(stmt))]


def period(f: Filters) -> tuple[date, date, str]:
    t = today()
    if f.date_from or f.date_to:
        start = f.date_from or date(2000, 1, 1)
        end = f.date_to or t
        return start, end, f"{start:%d %b %Y} – {end:%d %b %Y}"
    if f.year and f.month:
        s, e = month_bounds(f.year, f.month)
        return s, e, month_label(f.year, f.month)
    if f.year:
        return date(f.year, 1, 1), date(f.year, 12, 31), str(f.year)
    s, e = month_bounds(t.year, t.month)
    return s, e, month_label(t.year, t.month)


def _sum(rows: list[Row]) -> Decimal:
    return sum((r.amount for r in rows), ZERO)


def _group(rows: list[Row], key) -> dict:
    out: dict = defaultdict(lambda: ZERO)
    for r in rows:
        out[key(r)] += r.amount
    return out


async def _names(db: AsyncSession, household_id: int):
    cats = {c.id: c for c in await category_service.list_categories(db, household_id, include_inactive=True)}
    members = {u.id: u.full_name for u in await users.household_users(db, household_id)}
    return cats, members


def _breakdown(totals: dict, whole: Decimal, label, extra=None) -> list[dict]:
    items = []
    for k, v in sorted(totals.items(), key=lambda kv: -kv[1]):
        item = {"key": k, "label": label(k), "amount": v, "pct": pct(v, whole)}
        if extra:
            item.update(extra(k))  # nosec B610 - a local callback, not Django's QuerySet.extra
        items.append(item)
    return items


async def dashboard(db: AsyncSession, household_id: int, f: Filters) -> dict:
    t = today()
    start, end, label = period(f)
    cats, members = await _names(db, household_id)
    rows = await load_rows(db, household_id, start, end, f)
    total = _sum(rows)

    # Summary cards (always relative to the real current IST date for "today"/"this month").
    m_start, m_end = month_bounds(t.year, t.month)
    py, pm = add_months(t.year, t.month, -1)
    p_start, p_end = month_bounds(py, pm)
    year_rows = await load_rows(db, household_id, date(t.year, 1, 1), date(t.year, 12, 31), f)
    month_rows = [r for r in year_rows if m_start <= r.d <= m_end]
    prev_rows = await load_rows(db, household_id, p_start, p_end, f)
    month_total, prev_total = _sum(month_rows), _sum(prev_rows)
    same_period_prev = _sum([r for r in prev_rows if r.d.day <= t.day])
    today_total = _sum([r for r in month_rows if r.d == t])
    by_cat_month = _group(month_rows, lambda r: r.category_id)
    top_cat = max(by_cat_month.items(), key=lambda kv: kv[1]) if by_cat_month else None
    budget = await budget_service.status(db, household_id, t.year, t.month)

    # Selected-period breakdowns for charts.
    by_cat = _group(rows, lambda r: r.category_id)
    by_member = _group(rows, lambda r: r.paid_by_id)
    by_method = _group(rows, lambda r: r.payment_method)
    days = (end - start).days + 1
    daily = []
    if days <= 92:
        per_day = _group(rows, lambda r: r.d)
        values = [per_day.get(start + timedelta(days=i), ZERO) for i in range(days)]
        nonzero = [v for v in values if v > 0]
        mean = (sum(nonzero, ZERO) / len(nonzero)) if nonzero else ZERO
        sd = Decimal(statistics.pstdev(nonzero)) if len(nonzero) > 1 else ZERO
        for i, v in enumerate(values):
            d = start + timedelta(days=i)
            daily.append({"date": d, "amount": v, "spike": bool(nonzero and len(nonzero) >= 5 and v > mean + 2 * sd)})

    from app.ml.dataset import history_start, ignored_months

    hs = await history_start(db, household_id)
    skip = await ignored_months(db, household_id)
    monthly = []
    for i in range(11, -1, -1):
        y, m = add_months(t.year, t.month, -i)
        if (hs and (y, m) < (hs.year, hs.month)) or (y, m) in skip:
            continue  # months before "count from" and admin-ignored months are left out of the trend charts
        monthly.append({"year": y, "month": m, "label": f"{calendar.month_abbr[m]} {y}"})
    first = monthly[0]
    hist_rows = await load_rows(db, household_id, date(first["year"], first["month"], 1), m_end, f)
    hist_by_month = _group(hist_rows, lambda r: (r.d.year, r.d.month))
    for item in monthly:
        item["amount"] = hist_by_month.get((item["year"], item["month"]), ZERO)
    for i, item in enumerate(monthly):
        item["change_pct"] = change_pct(item["amount"], monthly[i - 1]["amount"]) if i else None

    # Category comparison over the last 6 months (top 6 categories).
    six = monthly[-6:]
    cat_month = _group([r for r in hist_rows if (r.d.year, r.d.month) >= (six[0]["year"], six[0]["month"])],
                       lambda r: (r.category_id, r.d.year, r.d.month))
    cat_tot = defaultdict(lambda: ZERO)
    for (cid, _, _), v in cat_month.items():
        cat_tot[cid] += v
    top = [cid for cid, _ in sorted(cat_tot.items(), key=lambda kv: -kv[1])[:6]]
    comparison = {"labels": [m["label"] for m in six], "series": [
        {"category_id": cid, "label": cats[cid].name if cid in cats else str(cid),
         "color": cats[cid].color if cid in cats else "",
         "values": [cat_month.get((cid, m["year"], m["month"]), ZERO) for m in six]} for cid in top]}

    def cat_label(cid):
        return cats[cid].name if cid in cats else "Unknown"

    return {
        "period": {"start": start, "end": end, "label": label, "today": t},
        "cards": {
            "month_total": month_total, "month_label": month_label(t.year, t.month),
            "today_total": today_total, "year_total": _sum(year_rows), "year": t.year,
            "avg_daily": (month_total / t.day).quantize(TWO),
            "top_category": ({"name": cat_label(top_cat[0]), "amount": top_cat[1], "pct": pct(top_cat[1], month_total)}
                             if top_cat else None),
            "budget": budget["overall"]["budget"], "budget_remaining": budget["overall"]["remaining"],
            "budget_utilization_pct": budget["overall"]["utilization_pct"],
            "transaction_count": len(month_rows), "prev_month_total": prev_total,
            "prev_month_label": month_label(py, pm), "mom_change_pct": change_pct(month_total, prev_total),
            "same_period_prev_total": same_period_prev,
            "mom_same_period_change_pct": change_pct(month_total, same_period_prev),
        },
        "selection": {"total": total, "count": len(rows), "stats": describe([r.amount for r in rows])},
        "by_category": _breakdown(by_cat, total, cat_label,
                                  lambda cid: {"color": cats[cid].color if cid in cats else "",
                                               "icon": cats[cid].icon if cid in cats else ""}),
        "by_member": _breakdown(by_member, total, lambda uid: members.get(uid, "Unassigned")),
        "by_payment_method": _breakdown(by_method, total, lambda m: m.replace("_", " ").title()),
        "daily": daily,
        "monthly": monthly,
        "category_comparison": comparison,
        "budget_vs_actual": budget,
        "history_start": hs,
        "ignored_months": sorted(f"{y}-{m:02d}" for y, m in skip),
    }


async def monthly_sheet(db: AsyncSession, household_id: int, year: int, month: int, f: Filters) -> dict:
    """Totals for the spreadsheet-style monthly view."""
    start, end = month_bounds(year, month)
    cats, members = await _names(db, household_id)
    rows = await load_rows(db, household_id, start, end, f)
    total = _sum(rows)
    per_day = _group(rows, lambda r: r.d)
    weeks = []
    d = start
    while d <= end:
        w_end = min(d + timedelta(days=6 - d.weekday()), end)
        amt = sum((v for k, v in per_day.items() if d <= k <= w_end), ZERO)
        weeks.append({"start": d, "end": w_end, "label": f"{d:%d %b} – {w_end:%d %b}", "amount": amt,
                      "pct": pct(amt, total)})
        d = w_end + timedelta(days=1)
    py, pm = add_months(year, month, -1)
    prev_total = _sum(await load_rows(db, household_id, *month_bounds(py, pm), f))
    return {
        "year": year, "month": month, "label": month_label(year, month), "total": total, "count": len(rows),
        "prev_total": prev_total, "change_pct": change_pct(total, prev_total),
        "daily": [{"date": k, "amount": v, "count": sum(1 for r in rows if r.d == k)}
                  for k, v in sorted(per_day.items())],
        "weekly": weeks,
        "by_category": _breakdown(_group(rows, lambda r: r.category_id), total,
                                  lambda c: cats[c].name if c in cats else "Unknown",
                                  lambda c: {"color": cats[c].color if c in cats else "",
                                             "icon": cats[c].icon if c in cats else ""}),
        "by_member": _breakdown(_group(rows, lambda r: r.paid_by_id), total, lambda u: members.get(u, "Unassigned")),
        "by_payment_method": _breakdown(_group(rows, lambda r: r.payment_method), total,
                                        lambda m: m.replace("_", " ").title()),
        "stats": describe([r.amount for r in rows]),
    }


async def months_with_data(db: AsyncSession, household_id: int) -> list[dict]:
    rows = await load_rows(db, household_id, None, None)
    by_month = _group(rows, lambda r: (r.d.year, r.d.month))
    t = today()
    by_month.setdefault((t.year, t.month), ZERO)
    return [{"year": y, "month": m, "label": month_label(y, m), "total": v}
            for (y, m), v in sorted(by_month.items(), reverse=True)]


async def category_trends(db: AsyncSession, household_id: int, months: int = 12) -> dict:
    t = today()
    sy, sm = add_months(t.year, t.month, -(months - 1))
    cats, _ = await _names(db, household_id)
    rows = await load_rows(db, household_id, date(sy, sm, 1), month_bounds(t.year, t.month)[1])
    grid = _group(rows, lambda r: (r.category_id, r.d.year, r.d.month))
    labels = []
    keys = []
    for i in range(months):
        y, m = add_months(sy, sm, i)
        keys.append((y, m))
        labels.append(f"{calendar.month_abbr[m]} {y}")
    series = []
    for cid, cat in cats.items():
        values = [grid.get((cid, y, m), ZERO) for y, m in keys]
        if any(values):
            series.append({"category_id": cid, "label": cat.name, "color": cat.color, "values": values,
                           "total": sum(values, ZERO)})
    series.sort(key=lambda s: -s["total"])
    return {"labels": labels, "series": series}


async def member_summary(db: AsyncSession, household_id: int, f: Filters) -> dict:
    start, end, label = period(f)
    _, members = await _names(db, household_id)
    rows = await load_rows(db, household_id, start, end, f)
    total = _sum(rows)
    counts = defaultdict(int)
    for r in rows:
        counts[r.paid_by_id] += 1
    items = _breakdown(_group(rows, lambda r: r.paid_by_id), total, lambda u: members.get(u, "Unassigned"),
                       lambda u: {"count": counts[u]})
    return {"period": label, "total": total, "items": items}
