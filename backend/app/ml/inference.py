"""Production predictions. Only the PUBLISHED model is used; without one, a clearly
labelled baseline (3-month moving average) is used instead.

Forecasts are made for the current IST month and the next month. The next month is
forecast recursively (the current month's forecast feeds its lag features).
Risk levels are rule-based ratios of expected spend to budget, *not* probabilities.
"""

from __future__ import annotations

import asyncio
import calendar
import logging
import uuid
from datetime import date
from decimal import Decimal

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutils import add_months, month_label, today, utcnow
from app.ml import data_validation, dataset, registry, training
from app.ml.feature_engineering import build_features, feature_matrix
from app.ml.preprocessing import extend_panel, monthly_panel
from app.models import MLModel, MLPrediction, RecurringExpense

log = logging.getLogger("app.ml")
TWO = Decimal("0.01")


def _dec(x: float | None) -> Decimal | None:
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return None
    return Decimal(str(round(float(x), 2))).quantize(TWO)


def risk_level(expected: float, actual: float, budget: float | None) -> str | None:
    if not budget:
        return None
    if actual > budget:
        return "EXCEEDED"
    ratio = expected / budget
    if ratio >= 1.0:
        return "HIGH"
    if ratio >= 0.9:
        return "MEDIUM"
    return "LOW"


def _forecast_sync(tx: pd.DataFrame, t: date, budgets: dict, booster, model_categories: list[int] | None) -> dict:
    tx = tx.copy()
    tx["month"] = pd.to_datetime(tx["expense_date"]).dt.to_period("M").dt.to_timestamp()
    cur = pd.Timestamp(year=t.year, month=t.month, day=1)
    nxt = cur + pd.offsets.MonthBegin(1)
    complete = tx[(tx["month"] < cur) & (tx["amount"] > 0)]
    current_actual = tx[tx["month"] == cur].groupby("category_id")["amount"].sum().to_dict()
    if complete.empty:
        return {"categories": [], "has_history": False, "current_actual": current_actual}
    last_complete = cur - pd.offsets.MonthBegin(1)
    panel = monthly_panel(complete, end_month=last_complete)
    cats = sorted(int(c) for c in panel["category_id"].unique())
    ext = extend_panel(panel, [cur, nxt])
    origin = panel["month"].min()

    def predict_month(frame: pd.DataFrame, month: pd.Timestamp) -> tuple[pd.DataFrame, np.ndarray, np.ndarray]:
        feat = build_features(frame, cats, budgets, origin=origin)
        rows = feat[feat["month"] == month]
        base = training.baseline_predict(rows)
        model_pred = training.predict(booster, feature_matrix(rows), model_categories) if booster is not None else None
        return rows, base, model_pred

    rows_c, base_c, model_c = predict_month(ext, cur)
    pred_c = model_c if model_c is not None else base_c
    ext2 = ext.copy()
    for cid, p in zip(rows_c["category_id"], pred_c, strict=True):
        ext2.loc[(ext2["category_id"] == cid) & (ext2["month"] == cur), ["amount", "txn_count"]] = [p, np.nan]
    rows_n, base_n, model_n = predict_month(ext2, nxt)
    pred_n = model_n if model_n is not None else base_n

    out = []
    pn = dict(zip(rows_n["category_id"], pred_n, strict=True))
    bn = dict(zip(rows_n["category_id"], base_n, strict=True))
    for cid, pc, bc in zip(rows_c["category_id"], pred_c, base_c, strict=True):
        out.append({"category_id": int(cid), "current_pred": float(pc), "current_baseline": float(bc),
                    "next_pred": float(pn.get(cid, 0.0)), "next_baseline": float(bn.get(cid, 0.0)),
                    "current_actual": float(current_actual.get(cid, 0.0))})
    # Categories with spending this month but no complete-month history.
    for cid, amt in current_actual.items():
        if cid not in cats:
            out.append({"category_id": int(cid), "current_pred": None, "current_baseline": None,
                        "next_pred": None, "next_baseline": None, "current_actual": float(amt)})
    return {"categories": out, "has_history": True, "current_actual": current_actual}


async def scheduled_rest_of_month(db: AsyncSession, household_id: int, t: date) -> dict[int, float]:
    """Recurring expenses (EMI, rent, salaries...) still due this month and not yet added, by category."""
    from app.services.recurring_service import amount_on, upcoming_dates

    month_end = date(t.year, t.month, calendar.monthrange(t.year, t.month)[1])
    rules = await db.scalars(select(RecurringExpense).where(RecurringExpense.household_id == household_id,
                                                            RecurringExpense.is_active.is_(True),
                                                            RecurringExpense.auto_create.is_(True)))
    out: dict[int, float] = {}
    for r in rules:
        due = sum(float(amount_on(r, d)) for d in upcoming_dates(r, month_end, limit=40))
        if due:
            out[r.category_id] = out.get(r.category_id, 0.0) + due
    return out


async def forecast(db: AsyncSession, household_id: int, persist: bool = True) -> dict:
    t = today()
    model: MLModel | None = await registry.published(db, household_id)
    booster = None
    if model is not None:
        try:
            booster = await registry.load_booster(model)
        except registry.ArtifactError:
            log.error("Published model v%s could not be loaded; falling back to baseline", model.version)
            model = None
    tx = await dataset.transactions(db, household_id)
    cats = await dataset.categories(db, household_id)
    ny, nm = add_months(t.year, t.month, 1)
    months = sorted({(y, m) for y, m in ((t.year, t.month), (ny, nm))} |
                    {add_months(t.year, t.month, -i) for i in range(1, 25)})
    budgets = await dataset.budgets(db, household_id, months)
    if tx.empty:
        tx = pd.DataFrame(columns=["id", "expense_date", "amount", "category_id", "category_name", "description"])
    res = await asyncio.to_thread(_forecast_sync, tx, t, budgets,
                                  booster, model.feature_schema.get("categories") if model else None)
    source = "model" if booster is not None else "baseline"
    unc = (model.metrics or {}).get("uncertainty", {}) if model else {}
    q_cat = unc.get("category_rel_error_q95")
    q_tot = unc.get("total_rel_error_q95")

    days_in_month = calendar.monthrange(t.year, t.month)[1]
    elapsed = t.day
    w = elapsed / days_in_month
    scheduled = await scheduled_rest_of_month(db, household_id, t)
    items = []
    tot = {"current_pred": 0.0, "current_actual": 0.0, "expected": 0.0, "next_pred": 0.0}
    for c in res["categories"]:
        cat = cats.get(c["category_id"])
        actual = c["current_actual"]
        due = scheduled.get(c["category_id"], 0.0)
        run_rate = actual / elapsed * days_in_month if elapsed else actual
        if c["current_pred"] is None:
            # No earlier months for this category: scaling a few days up to a month turns one-off
            # payments (school fees, repairs) into huge numbers, so expect only what is spent plus what is due.
            expected, basis = actual + due, "spent_and_scheduled"
        else:
            # Blend: early in the month trust the forecast, later trust actual spending;
            # never below what is spent plus recurring payments still due.
            expected, basis = max(actual + due, w * run_rate + (1 - w) * c["current_pred"]), "forecast_blend"
        budget = budgets.get((c["category_id"], t.year, t.month))
        item = {
            "category_id": c["category_id"], "category": cat.name if cat else str(c["category_id"]),
            "icon": cat.icon if cat else "", "color": cat.color if cat else "",
            "current_month_forecast": _dec(c["current_pred"]), "actual_so_far": _dec(actual),
            "expected_month_end": _dec(expected), "expected_basis": basis, "next_month_forecast": _dec(c["next_pred"]),
            "baseline_next_month": _dec(c["next_baseline"]), "budget": _dec(budget),
            "risk_level": risk_level(expected, actual, budget),
        }
        if q_cat is not None and c["next_pred"] is not None:
            item["next_month_range"] = [_dec(max(0.0, c["next_pred"] * (1 - q_cat))), _dec(c["next_pred"] * (1 + q_cat))]
        items.append(item)
        tot["current_actual"] += actual
        tot["expected"] += expected
        tot["current_pred"] += c["current_pred"] or 0.0
        tot["next_pred"] += c["next_pred"] or 0.0
    items.sort(key=lambda i: -(i["next_month_forecast"] or 0))
    overall_budget = budgets.get((None, t.year, t.month))
    summary = {
        "current_month": month_label(t.year, t.month), "next_month": month_label(ny, nm),
        "days_elapsed": elapsed, "days_in_month": days_in_month,
        "current_month_forecast": _dec(tot["current_pred"]), "actual_so_far": _dec(tot["current_actual"]),
        "expected_month_end": _dec(tot["expected"]), "next_month_forecast": _dec(tot["next_pred"]),
        "budget": _dec(overall_budget), "budget_risk_level": risk_level(tot["expected"], tot["current_actual"], overall_budget),
        "budget_expected_utilization_pct": round(tot["expected"] / overall_budget * 100, 1) if overall_budget else None,
    }
    if q_tot is not None:
        summary["next_month_range"] = [_dec(max(0.0, tot["next_pred"] * (1 - q_tot))), _dec(tot["next_pred"] * (1 + q_tot))]
        summary["range_note"] = (f"95% prediction interval from out-of-sample errors in {unc.get('total_folds')} "
                                 "validation months (conformal method). With few months it is approximate.")
        summary["interval_level"] = 0.95
    batch = uuid.uuid4().hex
    if persist and res["has_history"]:
        now = utcnow()
        for i in items:
            if i["next_month_forecast"] is not None:
                db.add(MLPrediction(household_id=household_id, model_id=model.id if model else None, source=source,
                                    target_year=ny, target_month=nm, category_id=i["category_id"],
                                    predicted_amount=i["next_month_forecast"],
                                    lower_amount=(i.get("next_month_range") or [None])[0],
                                    upper_amount=(i.get("next_month_range") or [None, None])[1],
                                    generated_at=now, batch_id=batch))
        db.add(MLPrediction(household_id=household_id, model_id=model.id if model else None, source=source,
                            target_year=ny, target_month=nm, category_id=None,
                            predicted_amount=summary["next_month_forecast"] or Decimal(0), generated_at=now,
                            batch_id=batch))
        await db.commit()
    return {
        "source": source,
        "source_label": (f"LightGBM model v{model.version} (published {model.published_at:%d %b %Y})" if model
                         else "Baseline: 3-month moving average per category (no published model yet)"),
        "model_version": model.version if model else None, "has_history": res["has_history"],
        "generated_at": utcnow(), "batch_id": batch, "summary": summary, "categories": items,
        "disclaimer": "Forecasts are estimates based on past spending and can be wrong. Risk levels compare expected "
                      "spending with your budget; they are not probabilities.",
    }


async def anomalies(db: AsyncSession, household_id: int, recent_days: int = 60) -> list[dict]:
    """Statistical anomaly detection: robust z-score (median/MAD) of each transaction
    within its category over the last 12 months."""
    tx = await dataset.transactions(db, household_id)
    if tx.empty:
        return []
    return await asyncio.to_thread(_anomalies_sync, tx, today(), recent_days)


def _anomalies_sync(tx: pd.DataFrame, t: date, recent_days: int) -> list[dict]:
    tx["expense_date"] = pd.to_datetime(tx["expense_date"])
    window = tx[tx["expense_date"] >= pd.Timestamp(t) - pd.Timedelta(days=365)]
    out = []
    for name, grp in window.groupby("category_name"):
        if len(grp) < 8:
            continue
        amounts = grp["amount"].to_numpy(dtype=float)
        z = data_validation.robust_z(amounts)
        med = float(np.median(amounts))
        for (_, row), score in zip(grp.iterrows(), z, strict=True):
            recent = row["expense_date"] >= pd.Timestamp(t) - pd.Timedelta(days=recent_days)
            if recent and score > data_validation.ROBUST_Z and row["amount"] >= 2 * med:
                out.append({"expense_id": int(row["id"]), "date": row["expense_date"].date(), "category": name,
                            "description": row["description"], "amount": _dec(row["amount"]),
                            "category_median": _dec(med), "robust_z": round(float(score), 1),
                            "times_median": round(float(row["amount"] / med), 1) if med else None})
    return sorted(out, key=lambda a: -a["robust_z"])
