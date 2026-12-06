"""Training-data validation and data-quality reporting.

Only *complete* months (before the current IST month) are used for training, so a
half-finished month never looks like a sudden drop in spending.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date

import numpy as np
import pandas as pd

MIN_COMPLETE_MONTHS = 6
MIN_TRANSACTIONS = 30
MIN_CATEGORY_MONTHS = 3  # categories with fewer active months are flagged as unreliable
ROBUST_Z = 3.5


@dataclass
class DataQualityReport:
    total_transactions: int = 0
    training_transactions: int = 0
    first_date: str | None = None
    last_complete_month: str | None = None
    complete_months: int = 0
    missing_months: list[str] = field(default_factory=list)
    categories: int = 0
    unreliable_categories: list[str] = field(default_factory=list)
    inactive_categories_used: list[str] = field(default_factory=list)
    invalid_amounts: int = 0
    missing_values: int = 0
    outliers: int = 0
    outlier_examples: list[dict] = field(default_factory=list)
    sufficient: bool = False
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def month_start(d: date) -> pd.Timestamp:
    return pd.Timestamp(year=d.year, month=d.month, day=1)


def robust_z(values: np.ndarray) -> np.ndarray:
    """Robust z-score using the median and MAD (resistant to the outliers it detects)."""
    if len(values) == 0:
        return np.array([])
    med = np.median(values)
    mad = np.median(np.abs(values - med))
    if mad == 0:
        return np.zeros_like(values, dtype=float)
    return 0.6745 * (values - med) / mad


def validate(tx: pd.DataFrame, today: date, inactive_category_names: set[str] | None = None) -> tuple[DataQualityReport, pd.DataFrame]:
    """Validate transactions. ``tx`` columns: expense_date (date), amount (float),
    category_id (int), category_name (str). Returns the report and the cleaned
    training transactions (complete months only)."""
    rep = DataQualityReport(total_transactions=int(len(tx)))
    if tx.empty:
        rep.reasons.append("No expenses have been recorded yet.")
        return rep, tx

    rep.missing_values = int(tx[["expense_date", "amount", "category_id"]].isna().any(axis=1).sum())
    clean = tx.dropna(subset=["expense_date", "amount", "category_id"]).copy()
    bad = clean["amount"] <= 0
    rep.invalid_amounts = int(bad.sum())
    clean = clean[~bad]
    clean["month"] = pd.to_datetime(clean["expense_date"]).dt.to_period("M").dt.to_timestamp()
    current = month_start(today)
    clean = clean[clean["month"] < current]  # complete months only
    rep.training_transactions = int(len(clean))
    if clean.empty:
        rep.reasons.append("There are no complete months of expenses yet (the current month is excluded).")
        return rep, clean

    first, last = clean["month"].min(), clean["month"].max()
    rep.first_date = str(pd.to_datetime(clean["expense_date"]).min().date())
    rep.last_complete_month = last.strftime("%B %Y")
    all_months = pd.date_range(first, last, freq="MS")
    all_months = all_months[~all_months.isin(tx.attrs.get("ignored_months", []))]  # admin-ignored months
    present = set(clean["month"].unique())
    rep.complete_months = len(all_months)
    rep.missing_months = [m.strftime("%B %Y") for m in all_months if m not in present]

    per_cat_months = clean.groupby("category_name")["month"].nunique()
    rep.categories = int(per_cat_months.size)
    rep.unreliable_categories = sorted(per_cat_months[per_cat_months < MIN_CATEGORY_MONTHS].index.tolist())
    if inactive_category_names:
        rep.inactive_categories_used = sorted(set(clean["category_name"]) & inactive_category_names)

    outlier_rows = []
    for name, grp in clean.groupby("category_name"):
        if len(grp) < 8:
            continue
        z = robust_z(grp["amount"].to_numpy(dtype=float))
        mask = z > ROBUST_Z
        for _, row in grp[mask].iterrows():
            outlier_rows.append({"date": str(row["expense_date"]), "category": name, "amount": round(float(row["amount"]), 2)})
    rep.outliers = len(outlier_rows)
    rep.outlier_examples = sorted(outlier_rows, key=lambda r: -r["amount"])[:10]

    if rep.complete_months < MIN_COMPLETE_MONTHS:
        rep.reasons.append(f"At least {MIN_COMPLETE_MONTHS} complete months of history are needed "
                           f"(found {rep.complete_months}).")
    if rep.training_transactions < MIN_TRANSACTIONS:
        rep.reasons.append(f"At least {MIN_TRANSACTIONS} expenses in complete months are needed "
                           f"(found {rep.training_transactions}).")
    if len(rep.missing_months) > rep.complete_months // 3:
        rep.reasons.append(f"Too many months without any expenses recorded ({len(rep.missing_months)}).")
    if rep.missing_months:
        rep.warnings.append(f"{len(rep.missing_months)} month(s) have no recorded expenses: "
                            + ", ".join(rep.missing_months[:6]))
    if rep.unreliable_categories:
        rep.warnings.append(f"{len(rep.unreliable_categories)} categories have fewer than {MIN_CATEGORY_MONTHS} months "
                            "of data; their forecasts are less reliable.")
    if rep.outliers:
        rep.warnings.append(f"{rep.outliers} unusually large expenses detected (robust z-score > {ROBUST_Z}). "
                            "They are kept, because real one-off costs are part of household spending.")
    if rep.invalid_amounts:
        rep.warnings.append(f"{rep.invalid_amounts} records with non-positive amounts were ignored.")
    rep.sufficient = not rep.reasons
    return rep, clean
