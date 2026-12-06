"""Explainable financial recommendations grounded in actual records.

Combines the forecast (published LightGBM model or labelled baseline), historical
spending, budgets, category comparisons and statistical anomaly detection.
Every recommendation states its supporting numbers, comparison period and source.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutils import add_months, month_bounds, month_label, today, utcnow
from app.ml import inference
from app.models import Category, Expense, MLRecommendation

UTILITY_NAMES = {"electricity", "water", "internet and broadband"}
MIN_ABS_CHANGE = Decimal("500")


def _inr(v) -> str:
    return f"₹{Decimal(v or 0):,.0f}"


async def _monthly_by_category(db: AsyncSession, household_id: int, months: int = 14) -> dict:
    t = today()
    sy, sm = add_months(t.year, t.month, -months)
    start = month_bounds(sy, sm)[0]
    from app.ml.dataset import history_start, ignored_months

    hs = await history_start(db, household_id)
    if hs and hs > start:
        start = hs
    skip = await ignored_months(db, household_id)
    rows = await db.execute(select(Expense.category_id, Expense.expense_date, Expense.amount).where(
        Expense.household_id == household_id, Expense.deleted_at.is_(None), Expense.expense_date >= start))
    out: dict = defaultdict(lambda: Decimal(0))
    for cid, d, amt in rows:
        if (d.year, d.month) not in skip:
            out[(cid, d.year, d.month)] += amt
    return out


async def generate(db: AsyncSession, household_id: int) -> list[MLRecommendation]:
    t = today()
    batch = uuid.uuid4().hex
    now = utcnow()
    fc = await inference.forecast(db, household_id, persist=True)
    src = fc["source_label"]
    cats = {c.id: c for c in (await db.scalars(select(Category).where(Category.household_id == household_id))).unique()}
    grid = await _monthly_by_category(db, household_id)
    recs: list[MLRecommendation] = []

    def add(kind, severity, title, explanation, *, data=None, category_id=None, period=None, action=None,
            confidence=None, source=src):
        recs.append(MLRecommendation(
            household_id=household_id, batch_id=batch, kind=kind, severity=severity, title=title,
            explanation=explanation, supporting_data=data, category_id=category_id,
            category_name=cats[category_id].name if category_id in cats else None, comparison_period=period,
            suggested_action=action, confidence=confidence, source=source, generated_at=now, for_date=t))

    s = fc["summary"]
    if fc["has_history"] and s["next_month_forecast"] is not None:
        rng = s.get("next_month_range")
        add("forecast", "info", f"Expected spending in {s['next_month']}: {_inr(s['next_month_forecast'])}",
            f"Based on your spending history, household expenses for {s['next_month']} are estimated at "
            f"{_inr(s['next_month_forecast'])}." + (f" A plausible range is {_inr(rng[0])} – {_inr(rng[1])}." if rng else ""),
            data={"forecast": str(s["next_month_forecast"]), "range": [str(x) for x in rng] if rng else None,
                  "top_categories": [{"category": i["category"], "forecast": str(i["next_month_forecast"])}
                                     for i in fc["categories"][:5] if i["next_month_forecast"] is not None]},
            period=f"History up to {month_label(*add_months(t.year, t.month, -1))}",
            action="Plan your monthly budget around this estimate and review the largest categories.",
            confidence=s.get("range_note") or ("Point estimate only; not enough validation history for a range."
                                               if fc["source"] == "model" else "Simple baseline estimate."))

    if s.get("budget") and s.get("budget_risk_level") in ("HIGH", "EXCEEDED", "MEDIUM"):
        sev = {"EXCEEDED": "danger", "HIGH": "danger", "MEDIUM": "warning"}[s["budget_risk_level"]]
        add("budget_risk", sev,
            f"Monthly budget {'already exceeded' if s['budget_risk_level'] == 'EXCEEDED' else 'likely to be exceeded'}",
            f"You have spent {_inr(s['actual_so_far'])} in {s['current_month']} after {s['days_elapsed']} of "
            f"{s['days_in_month']} days. Expected month-end spending is {_inr(s['expected_month_end'])} against a budget "
            f"of {_inr(s['budget'])} ({s['budget_expected_utilization_pct']}%).",
            data={"actual_so_far": str(s["actual_so_far"]), "expected_month_end": str(s["expected_month_end"]),
                  "budget": str(s["budget"]), "risk_level": s["budget_risk_level"]},
            period=s["current_month"], action="Postpone non-essential purchases for the rest of the month.",
            confidence="Risk level is a rule-based ratio of expected spending to budget, not a probability.")
    for i in fc["categories"]:
        if i.get("risk_level") in ("HIGH", "EXCEEDED"):
            add("category_budget_risk", "warning", f"{i['category']}: budget at risk",
                f"{i['category']} spending is {_inr(i['actual_so_far'])} so far, expected {_inr(i['expected_month_end'])} "
                f"by month-end against a budget of {_inr(i['budget'])}.",
                data={k: str(i[k]) for k in ("actual_so_far", "expected_month_end", "budget", "risk_level")},
                category_id=i["category_id"], period=s["current_month"],
                action=f"Review upcoming {i['category'].lower()} purchases.",
                confidence="Rule-based risk level, not a probability.")

    # Category trends: last complete month vs the average of the 3 months before it.
    ly, lm = add_months(t.year, t.month, -1)
    prev3 = [add_months(ly, lm, -k) for k in (1, 2, 3)]
    for cid, cat in cats.items():
        last = grid.get((cid, ly, lm), Decimal(0))
        hist = [grid.get((cid, y, m), Decimal(0)) for y, m in prev3]
        if sum(1 for h in hist if h > 0) < 2:
            continue
        avg = sum(hist, Decimal(0)) / 3
        if avg <= 0:
            continue
        change = (last - avg) / avg * 100
        if abs(last - avg) < MIN_ABS_CHANGE or abs(change) < 20:
            continue
        up = change > 0
        is_util = cat.name.lower() in UTILITY_NAMES
        add("utility_spike" if (is_util and up) else "category_trend", "warning" if up else "success",
            f"{'Unusually high' if is_util and up else ('Higher' if up else 'Lower')} {cat.name.lower()} spending",
            f"{cat.name} spending in {month_label(ly, lm)} was {_inr(last)}, {abs(change):.0f}% "
            f"{'above' if up else 'below'} the previous 3-month average of {_inr(avg)}.",
            data={"last_month": str(last), "three_month_average": str(avg.quantize(Decimal('0.01'))),
                  "change_pct": round(float(change), 1), "months": [month_label(y, m) for y, m in prev3]},
            category_id=cid, period=f"{month_label(ly, lm)} vs {month_label(*prev3[-1])} – {month_label(*prev3[0])}",
            action=(f"Check recent {cat.name.lower()} bills for errors or unusual usage." if is_util and up else
                    f"Look at what drove the increase in {cat.name.lower()}." if up else
                    "Nice work - keep it up."),
            confidence="Descriptive comparison of recorded expenses.", source="Rule: 3-month average comparison")

    for a in (await inference.anomalies(db, household_id))[:3]:
        add("anomaly", "warning", f"Unusual expense: {a['description']} ({_inr(a['amount'])})",
            f"This {a['category'].lower()} expense on {a['date']:%d %b %Y} is {a['times_median']}× the typical "
            f"amount for this category ({_inr(a['category_median'])}).",
            data={k: str(v) for k, v in a.items()}, category_id=None, period="Last 12 months",
            action="Confirm the amount is correct, or tag it as a one-off expense.",
            confidence=f"Robust z-score {a['robust_z']} (median/MAD method; > 3.5 is flagged).",
            source="Statistical anomaly detection (robust z-score)")

    month_total = await db.scalar(select(func.sum(Expense.amount)).where(
        Expense.household_id == household_id, Expense.deleted_at.is_(None),
        Expense.expense_date.between(*month_bounds(ly, lm))))
    if month_total:
        top = max(((cid, grid.get((cid, ly, lm), Decimal(0))) for cid in cats), key=lambda kv: kv[1], default=None)
        if top and top[1] > 0:
            share = top[1] / month_total * 100
            add("top_category", "info", f"{cats[top[0]].name} was your biggest expense in {month_label(ly, lm)}",
                f"{cats[top[0]].name} accounted for {_inr(top[1])} ({share:.0f}%) of {_inr(month_total)} total spending.",
                data={"amount": str(top[1]), "share_pct": round(float(share), 1), "month_total": str(month_total)},
                category_id=top[0], period=month_label(ly, lm),
                action="Small savings in your largest category have the biggest effect.",
                confidence="Descriptive statistic from recorded expenses.", source="Rule: category share")

    db.add_all(recs)
    await db.commit()
    return recs


async def latest(db: AsyncSession, household_id: int) -> list[MLRecommendation]:
    last = await db.scalar(select(MLRecommendation.batch_id).where(MLRecommendation.household_id == household_id)
                           .order_by(MLRecommendation.id.desc()).limit(1))
    if not last:
        return []
    return list(await db.scalars(select(MLRecommendation).where(MLRecommendation.batch_id == last)
                                 .order_by(MLRecommendation.id)))
