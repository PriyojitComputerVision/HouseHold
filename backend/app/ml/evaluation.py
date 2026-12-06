"""Forecast metrics and the model recommendation logic.

Metrics are reported for two levels separately:
* category level – each category-month prediction;
* total level    – the household's monthly total (sum over categories).
MAPE is only reported when every actual value is clearly positive (otherwise it is
undefined or explodes); R² only when there are enough points with variance.
"""

from __future__ import annotations

import asyncio
import math

import numpy as np

from app.models.enums import ModelRecommendation


def metrics(y_true, y_pred) -> dict:
    y = np.asarray(y_true, dtype=float)
    p = np.asarray(y_pred, dtype=float)
    n = int(len(y))
    if n == 0:
        return {"n": 0, "mae": None, "rmse": None, "wape": None, "r2": None, "mape": None,
                "mape_note": "No validation data", "bias": None}
    err = p - y
    abs_sum = float(np.abs(y).sum())
    out = {
        "n": n,
        "mae": round(float(np.mean(np.abs(err))), 2),
        "rmse": round(float(math.sqrt(np.mean(err ** 2))), 2),
        "wape": round(float(np.abs(err).sum() / abs_sum * 100), 2) if abs_sum > 0 else None,
        "bias": round(float(err.sum() / abs_sum * 100), 2) if abs_sum > 0 else None,
        "actual_total": round(float(y.sum()), 2),
        "predicted_total": round(float(p.sum()), 2),
        "loss": "MAE (primary), RMSE and WAPE; LightGBM is trained on Tweedie deviance",
    }
    out["ci95"] = bootstrap_ci(y, p)
    if n >= 5 and float(np.var(y)) > 0:
        ss_res = float((err ** 2).sum())
        ss_tot = float(((y - y.mean()) ** 2).sum())
        out["r2"] = round(1 - ss_res / ss_tot, 3)
    else:
        out["r2"] = None
        out["r2_note"] = "Not reported: too few points or no variance"
    threshold = max(1.0, 0.05 * float(np.mean(np.abs(y))))
    if np.all(np.abs(y) >= threshold):
        out["mape"] = round(float(np.mean(np.abs(err) / np.abs(y)) * 100), 2)
    else:
        out["mape"] = None
        out["mape_note"] = "Not meaningful: some actual values are zero or near zero"
    return out


CI_LEVEL = 0.95
BOOTSTRAP_SAMPLES = 1000


def bootstrap_ci(y_true, y_pred, *, level: float = CI_LEVEL, samples: int = BOOTSTRAP_SAMPLES,
                 seed: int = 20261206) -> dict:
    """Percentile-bootstrap confidence intervals for the loss metrics (MAE, RMSE, WAPE).

    The validation points are resampled with replacement; each resample gives one value of
    every loss, and the (2.5%, 97.5%) percentiles form the 95% interval. A fixed seed keeps
    results reproducible. Needs at least 5 points, otherwise the interval is meaningless.
    """
    y = np.asarray(y_true, dtype=float)
    p = np.asarray(y_pred, dtype=float)
    n = len(y)
    if n < 5:
        return {"level": level, "method": "bootstrap", "available": False,
                "note": "Not enough validation points for a confidence interval (need 5+)."}
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n, size=(samples, n))
    err = p[idx] - y[idx]
    abs_err = np.abs(err)
    mae = abs_err.mean(axis=1)
    rmse = np.sqrt((err ** 2).mean(axis=1))
    denom = np.abs(y[idx]).sum(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        wape = np.where(denom > 0, abs_err.sum(axis=1) / denom * 100, np.nan)
    lo, hi = (1 - level) / 2 * 100, (1 + level) / 2 * 100

    def band(v):
        v = v[np.isfinite(v)]
        return [round(float(np.percentile(v, lo)), 2), round(float(np.percentile(v, hi)), 2)] if len(v) else None

    return {"level": level, "method": f"percentile bootstrap, {samples} resamples", "available": True,
            "mae": band(mae), "rmse": band(rmse), "wape": band(wape)}


def conformal_quantile(abs_rel_errors, level: float = CI_LEVEL) -> float | None:
    """Split-conformal quantile of out-of-sample relative errors.

    Uses the finite-sample corrected rank ceil((n+1)*level)/n so the interval
    [pred*(1-q), pred*(1+q)] covers about ``level`` of future values when errors are
    exchangeable. With too few points the max error is used (conservative)."""
    e = np.sort(np.asarray(abs_rel_errors, dtype=float))
    e = e[np.isfinite(e)]
    n = len(e)
    if n == 0:
        return None
    k = math.ceil((n + 1) * level)
    return float(e[min(k, n) - 1])


def improvement(model_wape: float | None, other_wape: float | None) -> float | None:
    """Relative WAPE improvement in percent (positive = model is better)."""
    if model_wape is None or other_wape in (None, 0):
        return None
    return round((other_wape - model_wape) / other_wape * 100, 2)


def recommend(*, data_sufficient: bool, folds: list[dict], cat_model: dict, cat_baseline: dict, total_model: dict,
              total_baseline: dict, production: dict | None, unreliable_share: float,
              validation_rows: int) -> tuple[str, list[str]]:
    reasons: list[str] = []
    if not data_sufficient:
        return ModelRecommendation.INSUFFICIENT_DATA, ["The data-quality checks did not pass."]
    if len(folds) < 2 or validation_rows < 12:
        reasons.append(f"Only {len(folds)} validation window(s) and {validation_rows} validation rows - "
                       "not enough evidence to judge reliability.")
        return ModelRecommendation.INSUFFICIENT_DATA, reasons

    imp_cat = improvement(cat_model.get("wape"), cat_baseline.get("wape"))
    imp_tot = improvement(total_model.get("wape"), total_baseline.get("wape"))
    wins = sum(1 for f in folds if f["model_wape"] is not None and f["baseline_wape"] is not None
               and f["model_wape"] <= f["baseline_wape"])
    fold_wapes = [f["model_wape"] for f in folds if f["model_wape"] is not None]
    unstable = len(fold_wapes) >= 2 and (np.std(fold_wapes) > 0.5 * max(np.mean(fold_wapes), 1e-9))

    reasons.append(f"Category-level WAPE {cat_model.get('wape')}% vs baseline {cat_baseline.get('wape')}% "
                   f"({'+' if (imp_cat or 0) >= 0 else ''}{imp_cat}% improvement).")
    reasons.append(f"Household-total WAPE {total_model.get('wape')}% vs baseline {total_baseline.get('wape')}% "
                   f"({'+' if (imp_tot or 0) >= 0 else ''}{imp_tot}% improvement).")
    reasons.append(f"Beat the baseline in {wins} of {len(folds)} validation months.")

    prod_worse = False
    if production and production.get("comparable"):
        imp_prod = improvement(cat_model.get("wape"), production["category"].get("wape"))
        reasons.append(f"Compared with the current production model (v{production['version']}): "
                       f"{'+' if (imp_prod or 0) >= 0 else ''}{imp_prod}% WAPE improvement.")
        prod_worse = imp_prod is not None and imp_prod < -5
    elif production:
        reasons.append("The current production model could not be compared fairly "
                       f"({production.get('note', 'no overlapping unseen validation months')}).")

    if unstable:
        reasons.append("Accuracy varies a lot between validation months (unstable).")
    if unreliable_share > 0.3:
        reasons.append(f"{unreliable_share:.0%} of categories have very little history.")

    if imp_cat is None or imp_cat < -5 or (imp_tot is not None and imp_tot < -10) or prod_worse:
        return ModelRecommendation.NOT_RECOMMENDED, reasons
    if imp_cat >= 5 and (imp_tot is None or imp_tot >= 0) and wins * 2 > len(folds) and not unstable \
            and unreliable_share <= 0.3:
        return ModelRecommendation.RECOMMENDED, reasons
    return ModelRecommendation.CONDITIONALLY_RECOMMENDED, reasons


# ---------------------------------------------------------------- async entry points
# The maths is CPU-bound NumPy; awaiting these runs it in a worker thread so the
# event loop (web requests) is never blocked.
async def ametrics(y_true, y_pred) -> dict:
    return await asyncio.to_thread(metrics, y_true, y_pred)


async def abootstrap_ci(y_true, y_pred, **kw) -> dict:
    return await asyncio.to_thread(lambda: bootstrap_ci(y_true, y_pred, **kw))


async def aconformal_quantile(abs_rel_errors, level: float = CI_LEVEL) -> float | None:
    return await asyncio.to_thread(conformal_quantile, abs_rel_errors, level)
