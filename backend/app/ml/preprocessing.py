"""Turn cleaned transactions into a monthly category panel (one row per category-month)."""

from __future__ import annotations

import pandas as pd


def monthly_panel(clean: pd.DataFrame, end_month: pd.Timestamp | None = None) -> pd.DataFrame:
    """Columns: category_id, month, amount, txn_count.

    Each category's series starts at its first month with spending (so a category added
    later is not treated as years of zero spending) and runs to ``end_month`` (default:
    the last month in the data) with zeros for months without spending.
    """
    if clean.empty:
        return pd.DataFrame(columns=["category_id", "month", "amount", "txn_count"])
    grouped = (clean.groupby(["category_id", "month"])
               .agg(amount=("amount", "sum"), txn_count=("amount", "size")).reset_index())
    end = end_month if end_month is not None else grouped["month"].max()
    frames = []
    for cid, grp in grouped.groupby("category_id"):
        months = pd.date_range(grp["month"].min(), end, freq="MS")
        months = months[~months.isin(clean.attrs.get("ignored_months", []))]
        full = pd.DataFrame({"category_id": cid, "month": months})
        full = full.merge(grp, on=["category_id", "month"], how="left")
        full["amount"] = full["amount"].fillna(0.0)
        full["txn_count"] = full["txn_count"].fillna(0).astype(int)
        frames.append(full)
    panel = pd.concat(frames, ignore_index=True)
    panel["category_id"] = panel["category_id"].astype(int)
    return panel.sort_values(["category_id", "month"]).reset_index(drop=True)


def extend_panel(panel: pd.DataFrame, months: list[pd.Timestamp]) -> pd.DataFrame:
    """Append future rows (amount unknown = NaN) for every category, for forecasting."""
    rows = []
    for cid in panel["category_id"].unique():
        for m in months:
            if not ((panel["category_id"] == cid) & (panel["month"] == m)).any():
                rows.append({"category_id": int(cid), "month": m, "amount": float("nan"), "txn_count": float("nan")})
    if not rows:
        return panel
    out = pd.concat([panel, pd.DataFrame(rows)], ignore_index=True)
    return out.sort_values(["category_id", "month"]).reset_index(drop=True)
