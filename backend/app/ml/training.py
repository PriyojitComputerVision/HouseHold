"""LightGBM training with chronological rolling-origin evaluation.

These functions are synchronous and CPU-bound; the worker runs them with
``asyncio.to_thread`` so the web server stays responsive.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from app.ml import evaluation
from app.ml.feature_engineering import CATEGORICAL, FEATURES, feature_matrix

log = logging.getLogger("app.ml")

BASELINE_NAME = "3-month moving average per category (seasonal-naive not used: needs 24+ months)"


def default_params(n_rows: int) -> dict:
    return {
        "objective": "tweedie",            # non-negative, zero-inflated spending amounts
        "tweedie_variance_power": 1.3,
        "n_estimators": 250,
        "learning_rate": 0.05,
        "num_leaves": 15,
        "max_depth": 5,
        "min_child_samples": int(max(3, min(20, n_rows // 25))),
        "subsample": 0.9,
        "subsample_freq": 1,
        "colsample_bytree": 0.9,
        "reg_lambda": 1.0,
        "random_state": 42,
        "n_jobs": 2,
        "verbose": -1,
    }


def trainable_rows(feat: pd.DataFrame) -> pd.DataFrame:
    """Rows with a known target and at least one month of prior history."""
    return feat[feat["amount"].notna() & (feat["months_of_history"] >= 1)]


def baseline_predict(feat: pd.DataFrame) -> np.ndarray:
    """3-month moving average of previous months (falls back to last month, then 0)."""
    b = feat["roll3_mean"].copy()
    b = b.fillna(feat["lag1"]).fillna(0.0)
    return b.to_numpy(dtype=float)


def fit(X: pd.DataFrame, y: pd.Series, params: dict):
    import lightgbm as lgb

    model = lgb.LGBMRegressor(**params)
    model.fit(X, y, categorical_feature=CATEGORICAL)
    return model


def predict(model_or_booster, X: pd.DataFrame, categories: list[int] | None = None) -> np.ndarray:
    """Predict non-negative amounts. ``categories`` re-encodes the category column to the
    model's own schema (categories unknown to the model become missing values)."""
    if categories is not None:
        X = X.copy()
        X["category"] = pd.Categorical(X["category"].astype(object).to_numpy(), categories=[int(c) for c in categories])
    p = model_or_booster.predict(X)
    return np.clip(np.asarray(p, dtype=float), 0, None)


def loss_curve(feat: pd.DataFrame, params: dict, max_points: int = 120) -> dict | None:
    """Training vs validation loss (Tweedie deviance) per boosting round, on the most recent
    validation month. Shows whether the model under- or over-fits."""
    import lightgbm as lgb

    folds = fold_months(feat)
    if not folds:
        return None
    m = folds[-1]
    data = trainable_rows(feat)
    train, test = data[data["month"] < m], data[data["month"] == m]
    if train.empty or test.empty:
        return None
    model = lgb.LGBMRegressor(**params)
    model.fit(feature_matrix(train), train["amount"], categorical_feature=CATEGORICAL,
              eval_X=(feature_matrix(train), feature_matrix(test)), eval_y=(train["amount"], test["amount"]),
              eval_names=["train", "validation"])
    res = model.evals_result_
    metric = next(iter(res["train"]))
    tr, va = res["train"][metric], res["validation"][metric]
    step = max(1, len(tr) // max_points)
    rounds = list(range(1, len(tr) + 1, step))
    best = int(np.argmin(va)) + 1
    return {"metric": metric, "validated_on": m.strftime("%B %Y"), "rounds": rounds,
            "train": [round(float(tr[i - 1]), 5) for i in rounds],
            "validation": [round(float(va[i - 1]), 5) for i in rounds],
            "best_round": best, "best_validation_loss": round(float(va[best - 1]), 5),
            "final_validation_loss": round(float(va[-1]), 5), "n_rounds": len(tr)}


@dataclass
class RollingResult:
    folds: list[dict] = field(default_factory=list)
    rows: pd.DataFrame | None = None  # category_id, month, actual, model, baseline, (production)


def fold_months(feat: pd.DataFrame, min_train_months: int = 4) -> list[pd.Timestamp]:
    months = sorted(trainable_rows(feat)["month"].unique())
    if len(months) <= min_train_months:
        return []
    k = 3 if len(months) >= min_train_months + 5 else (2 if len(months) >= min_train_months + 3 else 1)
    return [pd.Timestamp(m) for m in months[-k:]]


def rolling_origin(feat: pd.DataFrame, params: dict, production=None, production_end: pd.Timestamp | None = None,
                   production_features: list[str] | None = None,
                   production_categories: list[int] | None = None) -> RollingResult:
    """Train on months < M, predict month M, for the last few months M (expanding window)."""
    data = trainable_rows(feat)
    res = RollingResult()
    pieces = []
    for m in fold_months(feat):
        train = data[data["month"] < m]
        test = data[data["month"] == m]
        if train.empty or test.empty:
            continue
        model = fit(feature_matrix(train), train["amount"], params)
        pm = predict(model, feature_matrix(test))
        pb = baseline_predict(test)
        piece = pd.DataFrame({"category_id": test["category_id"].to_numpy(), "month": m,
                              "actual": test["amount"].to_numpy(dtype=float), "model": pm, "baseline": pb})
        prod_ok = (production is not None and production_end is not None and m > production_end
                   and production_features == FEATURES)
        piece["production"] = (predict(production, feature_matrix(test), production_categories)
                               if prod_ok else np.nan)
        pieces.append(piece)
        mm = evaluation.metrics(piece["actual"], piece["model"])
        mb = evaluation.metrics(piece["actual"], piece["baseline"])
        res.folds.append({
            "month": m.strftime("%B %Y"), "train_rows": int(len(train)), "validation_rows": int(len(test)),
            "train_months": int(train["month"].nunique()),
            "model_wape": mm["wape"], "baseline_wape": mb["wape"], "model_mae": mm["mae"], "baseline_mae": mb["mae"],
            "actual_total": round(float(piece["actual"].sum()), 2),
            "model_total": round(float(piece["model"].sum()), 2),
            "baseline_total": round(float(piece["baseline"].sum()), 2),
        })
    res.rows = pd.concat(pieces, ignore_index=True) if pieces else pd.DataFrame(
        columns=["category_id", "month", "actual", "model", "baseline", "production"])
    return res


def totals(rows: pd.DataFrame, col: str) -> tuple[np.ndarray, np.ndarray]:
    g = rows.groupby("month")[["actual", col]].sum()
    return g["actual"].to_numpy(), g[col].to_numpy()


def shap_importance(model, X: pd.DataFrame, top: int = 12) -> list[dict]:
    """Mean |SHAP| per feature on the training data (falls back to gain importance)."""
    try:
        import shap

        explainer = shap.TreeExplainer(model.booster_ if hasattr(model, "booster_") else model)
        values = explainer.shap_values(X)
        imp = np.abs(np.asarray(values)).mean(axis=0)
        method = "mean |SHAP|"
    except Exception as exc:  # SHAP is optional for explanations; never fail training
        log.warning("SHAP explanation unavailable, using gain importance: %s", exc)
        booster = model.booster_ if hasattr(model, "booster_") else model
        imp = booster.feature_importance(importance_type="gain")
        method = "LightGBM gain"
    total = float(np.sum(imp)) or 1.0
    order = np.argsort(imp)[::-1][:top]
    return [{"feature": X.columns[i], "importance": round(float(imp[i]), 4),
             "share_pct": round(float(imp[i]) / total * 100, 1), "method": method} for i in order]


# ---------------------------------------------------------------- async entry points
async def afit(X: pd.DataFrame, y: pd.Series, params: dict):
    return await asyncio.to_thread(fit, X, y, params)


async def aloss_curve(feat: pd.DataFrame, params: dict, max_points: int = 120) -> dict | None:
    return await asyncio.to_thread(loss_curve, feat, params, max_points)


async def arolling_origin(feat: pd.DataFrame, params: dict, **kw) -> RollingResult:
    return await asyncio.to_thread(lambda: rolling_origin(feat, params, **kw))
