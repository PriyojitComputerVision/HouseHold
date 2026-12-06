"""Leakage-safe feature engineering.

Every history-based feature is computed from values *shifted by at least one
month*, so the features for month M only use information available before M
starts. Calendar features (month, days in month, weekend days) and budgets
(set in advance) are known at prediction time. The same function is used for
training and inference so the schemas always match.
"""

from __future__ import annotations

import calendar

import numpy as np
import pandas as pd

FEATURE_SCHEMA_VERSION = 1
FEATURES = [
    "category", "month_of_year", "quarter", "month_sin", "month_cos", "t_index", "days_in_month", "weekend_days",
    "lag1", "lag2", "lag3", "lag12", "roll3_mean", "roll6_mean", "roll3_std", "expanding_mean", "trend_3v6",
    "cnt_lag1", "cnt_roll3", "months_of_history", "hh_lag1", "hh_roll3", "hh_roll6", "cat_share_roll3",
    "budget", "budget_util_lag1",
]
CATEGORICAL = ["category"]


def _weekend_days(ts: pd.Timestamp) -> int:
    days = calendar.monthrange(ts.year, ts.month)[1]
    first_wd = ts.weekday()
    return sum(1 for d in range(days) if (first_wd + d) % 7 >= 5)


def build_features(panel: pd.DataFrame, categories: list[int], budgets: dict | None = None,
                   origin: pd.Timestamp | None = None) -> pd.DataFrame:
    """panel: category_id, month, amount (NaN for future), txn_count.
    budgets: {(category_id, year, month): amount}; category_id None = overall.
    categories: the fixed category list (model schema) for the categorical encoding."""
    df = panel.sort_values(["category_id", "month"]).copy().reset_index(drop=True)
    budgets = budgets or {}
    origin = origin if origin is not None else df["month"].min()

    g = df.groupby("category_id", group_keys=False)
    prev = g["amount"].shift(1)
    df["lag1"] = prev
    df["lag2"] = g["amount"].shift(2)
    df["lag3"] = g["amount"].shift(3)
    df["lag12"] = g["amount"].shift(12)
    df["_prev"] = prev
    gp = df.groupby("category_id", group_keys=False)["_prev"]
    df["roll3_mean"] = gp.transform(lambda s: s.rolling(3, min_periods=1).mean())
    df["roll6_mean"] = gp.transform(lambda s: s.rolling(6, min_periods=1).mean())
    df["roll3_std"] = gp.transform(lambda s: s.rolling(3, min_periods=2).std())
    df["expanding_mean"] = gp.transform(lambda s: s.expanding(min_periods=1).mean())
    df["trend_3v6"] = df["roll3_mean"] - df["roll6_mean"]
    df["cnt_lag1"] = g["txn_count"].shift(1)
    df["_cnt_prev"] = df["cnt_lag1"]
    df["cnt_roll3"] = df.groupby("category_id", group_keys=False)["_cnt_prev"].transform(
        lambda s: s.rolling(3, min_periods=1).mean())
    df["months_of_history"] = g.cumcount()

    # Household-level totals (shifted), joined back by month.
    totals = df.groupby("month")["amount"].sum(min_count=1).sort_index()
    all_months = pd.date_range(totals.index.min(), totals.index.max(), freq="MS")
    totals = totals.reindex(all_months)
    hh = pd.DataFrame({"month": all_months})
    hh_prev = totals.shift(1)
    hh["hh_lag1"] = hh_prev.to_numpy()
    hh["hh_roll3"] = hh_prev.rolling(3, min_periods=1).mean().to_numpy()
    hh["hh_roll6"] = hh_prev.rolling(6, min_periods=1).mean().to_numpy()
    df = df.merge(hh, on="month", how="left")
    df["cat_share_roll3"] = np.where(df["hh_roll3"] > 0, df["roll3_mean"] / df["hh_roll3"], np.nan)

    m = df["month"]
    df["month_of_year"] = m.dt.month
    df["quarter"] = m.dt.quarter
    df["month_sin"] = np.sin(2 * np.pi * df["month_of_year"] / 12)
    df["month_cos"] = np.cos(2 * np.pi * df["month_of_year"] / 12)
    df["t_index"] = (m.dt.year - origin.year) * 12 + (m.dt.month - origin.month)
    df["days_in_month"] = m.dt.days_in_month
    df["weekend_days"] = m.map(_weekend_days)

    def _budget(row, offset: int = 0):
        y, mo = row["month"].year, row["month"].month
        idx = y * 12 + mo - 1 - offset
        return budgets.get((int(row["category_id"]), idx // 12, idx % 12 + 1), np.nan)

    if budgets:
        df["budget"] = df.apply(_budget, axis=1)
        prev_budget = df.apply(lambda r: _budget(r, 1), axis=1)
        df["budget_util_lag1"] = np.where(prev_budget > 0, df["lag1"] / prev_budget, np.nan)
    else:
        df["budget"] = np.nan
        df["budget_util_lag1"] = np.nan

    df["category"] = pd.Categorical(df["category_id"], categories=categories)
    return df.drop(columns=["_prev", "_cnt_prev"])


def feature_matrix(df: pd.DataFrame) -> pd.DataFrame:
    X = df[FEATURES].copy()
    for col in FEATURES:
        if col not in CATEGORICAL:
            X[col] = X[col].astype(float)
    return X


def schema(categories: list[int]) -> dict:
    return {"version": FEATURE_SCHEMA_VERSION, "features": FEATURES, "categorical": CATEGORICAL,
            "categories": [int(c) for c in categories], "target": "monthly category spend (INR)",
            "granularity": "category x calendar month"}
