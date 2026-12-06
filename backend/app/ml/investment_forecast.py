"""Investment valuation, returns (XIRR) and forecasting with 95% intervals.

Model choice is deliberate — the right tool depends on how each holding grows:

* Fixed / administered-rate holdings (FD, RD, bonds, PPF, EPF, SSY, LIC with a rate):
  value follows compound-interest maths exactly. Contracted rates (FD/RD/bonds) give a
  single path; administered rates that the government revises (PPF, EPF, SSY) and LIC
  bonus rates get a ±1 percentage-point band.

* Market-linked holdings (shares, mutual funds, NPS, gold, property, other):
  monthly log-returns are estimated from the household's own valuation snapshots
  (flows removed with the Modified Dietz method) and *shrunk* towards a conservative
  long-run assumption for the asset class — with little history the assumption dominates,
  with years of history the data does. This "learned drift" model is only used when a
  rolling-origin backtest on the holding's own history shows a loss no worse than a
  no-growth random-walk baseline; otherwise the baseline is used. The loss (MAE of
  period log-returns) is reported with a 95% bootstrap confidence interval together with
  the empirical coverage of the 95% interval. Forecasts are 2.5% / 50% / 97.5% percentiles
  of 2,000 Monte-Carlo paths (log-normal returns plus planned contributions).

  A tree model (LightGBM) is intentionally NOT used here: a household has at most a few
  dozen valuation points per holding, far too few for a non-parametric learner, and
  market returns are close to unpredictable from their own past. A simple, honest
  model with calibrated uncertainty is the better model.

All functions are synchronous CPU work; ``forecast_portfolio_async`` runs them in a
worker thread so the event loop is never blocked.
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from app.ml import evaluation

Z95 = 1.959963984540054
PATHS = 2000
SEED = 20261206

# Conservative long-run *annual* assumptions (median growth, volatility) for India.
# They are priors, not promises, and are always labelled as such in the output.
PRIORS = {
    "SHARES": (0.10, 0.20, "listed Indian equities"),
    "MUTUAL_FUND": (0.09, 0.15, "diversified mutual funds"),
    "NPS": (0.085, 0.09, "NPS (mixed equity/debt)"),
    "GOLD": (0.07, 0.14, "gold"),
    "REAL_ESTATE": (0.05, 0.08, "residential property"),
    "OTHER": (0.05, 0.10, "other assets"),
}
PRIOR_STRENGTH_MONTHS = 36          # how many months of data weigh as much as the prior
ADMINISTERED = {"PPF", "EPF", "SSY", "LIC"}
RATE_BAND = 0.01                    # ±1 percentage point for administered / bonus rates
LIC_ASSUMED_RATE = 0.05             # when no rate and no expected maturity value is given
# Typical rates (% a year) used when the person does not know the rate; always shown as an assumption
# with a ±1 point band. PPF/EPF/SSY: current government rates; LIC: typical endowment bonus yield.
TYPICAL_RATES = {"PPF": 7.1, "EPF": 8.25, "SSY": 8.2, "LIC": LIC_ASSUMED_RATE * 100, "FD": 7.0, "RD": 6.8,
                 "BONDS": 7.5}
FREQ_MONTHS = {"MONTHLY": 1, "QUARTERLY": 3, "HALF_YEARLY": 6, "YEARLY": 12}
COMPOUND_PER_YEAR = {"MONTHLY": 12, "QUARTERLY": 4, "HALF_YEARLY": 2, "YEARLY": 1}


@dataclass
class Holding:
    id: int
    name: str
    type: str
    start_date: date
    maturity_date: date | None = None
    rate: float | None = None                 # % per year
    compounding: str = "YEARLY"
    contribution: float = 0.0                 # planned future contribution
    contribution_frequency: str = "NONE"
    expected_maturity_value: float | None = None
    flows: list[tuple[date, str, float]] = field(default_factory=list)   # (date, kind, amount)
    valuations: list[tuple[date, float]] = field(default_factory=list)   # (as_of, value)
    is_active: bool = True
    assumed_growth_pct: float | None = None  # admin's expected yearly return for this type (replaces the default)


# ---------------------------------------------------------------- small helpers
def months_between(a: date, b: date) -> float:
    return (b.year - a.year) * 12 + (b.month - a.month) + (b.day - a.day) / 30.4375


def add_months(d: date, k: int) -> date:
    t = d.year * 12 + d.month - 1 + k
    y, m = divmod(t, 12)
    import calendar

    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def monthly_factor(rate_pct: float, compounding: str) -> float:
    """Monthly growth factor equivalent to a nominal annual rate with the given compounding."""
    k = COMPOUND_PER_YEAR.get(compounding, 1)
    effective = (1 + rate_pct / 100 / k) ** k - 1
    return (1 + effective) ** (1 / 12)


def signed_flow(kind: str, amount: float) -> float:
    """Flow from the holding's point of view: money in (+), money out (−)."""
    return amount if kind == "CONTRIBUTION" else -amount if kind == "WITHDRAWAL" else 0.0


def xirr(cashflows: list[tuple[date, float]]) -> float | None:
    """Annualised money-weighted return. Investor view: contributions negative, money back positive."""
    flows = sorted((d, v) for d, v in cashflows if v)
    if len(flows) < 2 or not (any(v < 0 for _, v in flows) and any(v > 0 for _, v in flows)):
        return None
    t0 = flows[0][0]
    if (flows[-1][0] - t0).days < 30:
        return None
    ts = np.array([(d - t0).days / 365.25 for d, _ in flows])
    vs = np.array([v for _, v in flows])

    def npv(r):
        return float(np.sum(vs / (1 + r) ** ts))

    lo, hi = -0.99, 10.0
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid)
        if abs(f_mid) < 1e-6:
            break
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return round((lo + hi) / 2 * 100, 2)


def future_contributions(h: Holding, today: date, months: int) -> np.ndarray:
    """Planned contribution per future month index 1..months (0 when none)."""
    out = np.zeros(months + 1)
    step = FREQ_MONTHS.get(h.contribution_frequency)
    if not step or not h.contribution or not h.is_active:
        return out
    k = 0
    d = h.start_date
    while d <= today:
        k += step
        d = add_months(h.start_date, k)
    while True:
        i = math.ceil(months_between(today, d) - 1e-9)
        if i > months or (h.maturity_date and d > h.maturity_date):
            break
        if i >= 1:
            out[i] += h.contribution
        k += step
        d = add_months(h.start_date, k)
    return out


# ---------------------------------------------------------------- current value
def current_value(h: Holding, today: date) -> tuple[float, str]:
    flows = [(d, signed_flow(k, a)) for d, k, a in h.flows if d <= today]
    rate = effective_rate(h)
    if h.valuations:
        vd, vv = max(h.valuations, key=lambda x: x[0])
        later = [(d, f) for d, f in flows if d > vd]
        if rate is not None:
            mf = monthly_factor(rate, h.compounding)
            value = vv * mf ** months_between(vd, today) + sum(f * mf ** months_between(d, today) for d, f in later)
            return max(0.0, value), f"statement of {vd:%d %b %Y} grown at {rate:.2f}% a year"
        return max(0.0, vv + sum(f for _, f in later)), f"statement of {vd:%d %b %Y}"
    if rate is not None and flows:
        mf = monthly_factor(rate, h.compounding)
        if h.maturity_date and today > h.maturity_date:
            end = h.maturity_date
        else:
            end = today
        value = sum(f * mf ** max(0.0, months_between(d, end)) for d, f in flows)
        return max(0.0, value), f"calculated at {'an assumed ' if rate_assumed(h) else ''}{rate:.2f}% a year"
    return max(0.0, sum(f for _, f in flows)), "at cost (add a valuation to see the market value)"


def rate_assumed(h: Holding) -> bool:
    """No rate entered and no maturity amount to aim for: a typical rate for the type is assumed."""
    return (h.type not in PRIORS and h.rate is None and h.type in TYPICAL_RATES
            and not (h.expected_maturity_value and h.maturity_date))


def effective_rate(h: Holding) -> float | None:
    if h.type in PRIORS:  # market-linked: no contractual rate
        return None
    if h.rate is not None:
        return float(h.rate)
    if rate_assumed(h):
        return h.assumed_growth_pct if h.assumed_growth_pct is not None else TYPICAL_RATES[h.type]
    return None


def summary(h: Holding, today: date) -> dict:
    contributed = sum(a for d, k, a in h.flows if k == "CONTRIBUTION" and d <= today)
    withdrawn = sum(a for d, k, a in h.flows if k == "WITHDRAWAL" and d <= today)
    income = sum(a for d, k, a in h.flows if k == "INCOME" and d <= today)
    fees = sum(a for d, k, a in h.flows if k == "FEE" and d <= today)
    value, basis = current_value(h, today)
    gain = value + withdrawn + income - contributed - fees
    cash = [(d, -a if k in ("CONTRIBUTION", "FEE") else a) for d, k, a in h.flows if d <= today]
    if value > 0:
        cash.append((today, value))
    return {
        "contributed": round(contributed, 2), "withdrawn": round(withdrawn, 2), "income": round(income, 2),
        "fees": round(fees, 2), "net_invested": round(contributed - withdrawn, 2),
        "current_value": round(value, 2), "value_basis": basis, "gain": round(gain, 2),
        "gain_pct": round(gain / contributed * 100, 2) if contributed else None,
        "xirr_pct": xirr(cash),
    }


# ---------------------------------------------------------------- market model
def period_log_returns(h: Holding) -> list[tuple[float, float]]:
    """(months, log-return) between consecutive valuations, flows removed (Modified Dietz)."""
    vals = sorted(h.valuations)
    out = []
    for (d0, v0), (d1, v1) in zip(vals, vals[1:], strict=False):
        m = months_between(d0, d1)
        if m < 0.5 or v0 <= 0:
            continue
        f = sum(signed_flow(k, a) for d, k, a in h.flows if d0 < d <= d1)
        denom = v0 + 0.5 * f
        if denom <= 0:
            continue
        r = (v1 - v0 - f) / denom
        if r <= -0.95:
            continue
        out.append((m, math.log1p(r)))
    return out


def shrunk_params(returns: list[tuple[float, float]], prior_g: float, prior_s: float) -> tuple[float, float, float]:
    """Monthly (drift, volatility) blending data with the prior. Returns (g_m, s_m, weight_on_data)."""
    pg_m = math.log1p(prior_g) / 12
    ps_m = prior_s / math.sqrt(12)
    if not returns:
        return pg_m, ps_m, 0.0
    months = np.array([m for m, _ in returns])
    lr = np.array([r for _, r in returns])
    total = float(months.sum())
    g_data = float(lr.sum() / total)
    w = total / (total + PRIOR_STRENGTH_MONTHS)
    g = w * g_data + (1 - w) * pg_m
    if len(lr) >= 3:
        resid = lr - g_data * months
        s2_data = float(np.sum(resid ** 2) / max(1.0, total - total / len(lr)))
        s2 = w * s2_data + (1 - w) * ps_m ** 2
    else:
        s2 = ps_m ** 2
    return g, math.sqrt(max(s2, 1e-8)), w


def backtest(returns: list[tuple[float, float]], prior_g: float, prior_s: float, min_train: int = 3) -> dict | None:
    """Rolling-origin one-step backtest: learned (shrunk) drift vs. no-growth baseline."""
    if len(returns) < min_train + 3:
        return None
    actual, drift_pred, base_pred, covered = [], [], [], []
    for k in range(min_train, len(returns)):
        g, s, _ = shrunk_params(returns[:k], prior_g, prior_s)
        m, r = returns[k]
        actual.append(r)
        drift_pred.append(g * m)
        base_pred.append(0.0)
        covered.append(abs(r - g * m) <= Z95 * s * math.sqrt(m))
    a, d, b = np.array(actual), np.array(drift_pred), np.array(base_pred)
    mae_d, mae_b = float(np.mean(np.abs(d - a))), float(np.mean(np.abs(b - a)))
    return {
        "loss": "MAE of period log-returns (≈ % error per period)", "periods": len(a),
        "model_mae": round(mae_d, 5), "baseline_mae": round(mae_b, 5),
        "model_mae_ci95": evaluation.bootstrap_ci(a, d).get("mae"),
        "baseline_mae_ci95": evaluation.bootstrap_ci(a, b).get("mae"),
        "interval_coverage_95": round(float(np.mean(covered)) * 100, 1),
        "winner": "learned_drift" if mae_d <= mae_b else "baseline",
    }


# ---------------------------------------------------------------- per-holding plan
@dataclass
class Plan:
    kind: str                      # fixed | linear | market
    method: str
    note: str
    g_m: float = 0.0               # monthly log drift (market) or log of monthly factor (fixed)
    s_m: float = 0.0               # monthly volatility (market)
    rate_lo: float | None = None   # monthly log factor bounds for administered rates
    rate_hi: float | None = None
    target: float | None = None    # linear: expected maturity value
    details: dict = field(default_factory=dict)


def plan_for(h: Holding, today: date) -> Plan:
    if h.type in PRIORS:
        prior_g, prior_s, label = PRIORS[h.type]
        if h.assumed_growth_pct is not None:
            prior_g = h.assumed_growth_pct / 100
        rets = period_log_returns(h)
        g, s, w = shrunk_params(rets, prior_g, prior_s)
        bt = backtest(rets, prior_g, prior_s)
        use_baseline = bt is not None and bt["winner"] == "baseline"
        details = {"history_periods": len(rets), "weight_on_your_data": round(w, 2),
                   "assumption": f"{prior_g * 100:.1f}% a year growth, {prior_s * 100:.0f}% volatility for {label}",
                   "backtest": bt}
        if use_baseline:
            return Plan("market", "No-growth baseline (random walk)",
                        "Your own history did not support a growth trend better than ‘no change’, so the forecast "
                        "assumes no growth; the range shows normal ups and downs.", 0.0, s, details=details)
        note = (f"Growth learned from {len(rets)} periods of your statements, blended with a long-run assumption "
                f"({round(w * 100)}% weight on your data)." if rets else
                f"No statement history yet — using a long-run assumption for {label}. Add valuations to improve it.")
        if bt is None and rets:
            note += " Not enough history to backtest yet (needs 6+ periods)."
        return Plan("market", "Learned drift, log-normal Monte-Carlo", note, g, s,
                    details={**details, "annual_growth_pct": round((math.exp(g * 12) - 1) * 100, 2),
                             "annual_volatility_pct": round(s * math.sqrt(12) * 100, 2)})
    rate = effective_rate(h)
    if rate is None and h.expected_maturity_value and h.maturity_date:
        return Plan("linear", "Straight line to the expected maturity value",
                    "No interest rate given; value moves evenly towards the maturity amount you entered.",
                    target=float(h.expected_maturity_value))
    if rate is None:
        return Plan("fixed", "Kept at current value", "No rate given — add an interest rate to see growth.", 0.0)
    g = math.log(monthly_factor(rate, h.compounding))
    if rate_assumed(h):
        lo = math.log(monthly_factor(max(0.0, rate - RATE_BAND * 100), h.compounding))
        hi = math.log(monthly_factor(rate + RATE_BAND * 100, h.compounding))
        return Plan("fixed", "Compound interest at an assumed typical rate",
                    f"No rate was entered, so a typical {rate:.2f}% a year is assumed with a ±1 point band. "
                    "Edit the investment and add the real rate (from the passbook or policy) for a sharper estimate.",
                    g, rate_lo=lo, rate_hi=hi, details={"assumed_rate_pct": rate})
    if h.type in ADMINISTERED:
        lo = math.log(monthly_factor(max(0.0, rate - RATE_BAND * 100), h.compounding))
        hi = math.log(monthly_factor(rate + RATE_BAND * 100, h.compounding))
        return Plan("fixed", "Compound interest with a rate band",
                    f"{rate:.2f}% a year with a ±1 point band because this rate can be revised.",
                    g, rate_lo=lo, rate_hi=hi)
    return Plan("fixed", "Compound interest (contracted rate)",
                f"{rate:.2f}% a year, compounded {h.compounding.lower().replace('_', '-')}. Contracted, so a single path "
                "(ignores default risk).", g)


def simulate(h: Holding, plan: Plan, v0: float, today: date, months: int, rng: np.random.Generator,
             z: np.ndarray | None = None, rate_u: np.ndarray | None = None) -> np.ndarray:
    """Paths (PATHS × months+1) of value. ``z`` (shared shocks) and ``rate_u`` allow portfolio correlation."""
    contrib = future_contributions(h, today, months)
    stop = months_between(today, h.maturity_date) if h.maturity_date else None
    out = np.empty((PATHS, months + 1))
    out[:, 0] = v0
    if plan.kind == "linear":
        total = max(1e-9, months_between(today, h.maturity_date))
        for t in range(1, months + 1):
            frac = min(1.0, t / total)
            out[:, t] = v0 + (plan.target - v0) * frac + contrib[: t + 1].sum()
        return out
    if plan.kind == "fixed":
        g = np.full(PATHS, plan.g_m)
        if plan.rate_lo is not None:
            u = rate_u if rate_u is not None else rng.uniform(size=PATHS)
            g = plan.rate_lo + (plan.rate_hi - plan.rate_lo) * u
        v = np.full(PATHS, v0)
        for t in range(1, months + 1):
            if stop is None or t <= stop:
                v = v * np.exp(g) + contrib[t]
            out[:, t] = v
        return out
    shocks = z if z is not None else rng.standard_normal((PATHS, months))
    v = np.full(PATHS, v0)
    for t in range(1, months + 1):
        v = v * np.exp(plan.g_m + plan.s_m * shocks[:, t - 1]) + contrib[t]  # g_m = median log drift
        out[:, t] = v
    return out


def _bands(paths: np.ndarray, months: int, today: date, years: int) -> list[dict]:
    pts = []
    for y in range(0, years + 1):
        t = min(months, y * 12)
        col = paths[:, t]
        pts.append({"year": y, "date": add_months(today, t).isoformat(),
                    "p2_5": round(float(np.percentile(col, 2.5)), 2), "p50": round(float(np.percentile(col, 50)), 2),
                    "p97_5": round(float(np.percentile(col, 97.5)), 2), "mean": round(float(col.mean()), 2)})
    return pts


# ---------------------------------------------------------------- portfolio
def forecast_portfolio(holdings: list[Holding], today: date, years: int = 10, correlation: float = 0.6) -> dict:
    years = max(1, min(60, years))  # up to 60 years (projection until a chosen age)
    months = years * 12
    rng = np.random.default_rng(SEED)
    common = rng.standard_normal((PATHS, months))     # shared market shock
    common_rate = rng.uniform(size=PATHS)             # rate revisions move together
    total = np.zeros((PATHS, months + 1))
    planned = np.zeros(months + 1)
    items = []
    for h in holdings:
        s = summary(h, today)
        if not h.is_active and s["current_value"] <= 0:
            continue
        plan = plan_for(h, today)
        z = math.sqrt(correlation) * common + math.sqrt(1 - correlation) * rng.standard_normal((PATHS, months))
        paths = simulate(h, plan, s["current_value"], today, months, rng, z=z, rate_u=common_rate)
        total += paths
        contrib = future_contributions(h, today, months)
        planned += np.cumsum(contrib)
        maturity = None
        if h.maturity_date and today < h.maturity_date:
            mt = min(months, math.ceil(months_between(today, h.maturity_date)))
            col = paths[:, mt]
            maturity = {"date": h.maturity_date.isoformat(), "within_horizon": months_between(today, h.maturity_date) <= months,
                        "p2_5": round(float(np.percentile(col, 2.5)), 2), "p50": round(float(np.percentile(col, 50)), 2),
                        "p97_5": round(float(np.percentile(col, 97.5)), 2)}
        items.append({"id": h.id, "name": h.name, "type": h.type, "summary": s, "method": plan.method,
                      "method_note": plan.note, "details": plan.details, "projection": _bands(paths, months, today, years),
                      "maturity": maturity})
    v_now = float(total[0, 0]) if holdings else 0.0
    proj = _bands(total, months, today, years)
    for p in proj:
        p["planned_contributions"] = round(float(planned[min(months, p["year"] * 12)]), 2)
    return {
        "as_of": today.isoformat(), "years": years, "interval_level": 0.95, "paths": PATHS,
        "current_value": round(v_now, 2), "portfolio": proj, "holdings": items,
        "method_note": ("Each holding uses the model that fits how it grows (see each one). The portfolio range combines "
                        f"{PATHS:,} simulated futures with market holdings moving together (correlation {correlation}). "
                        "Ranges are 95% intervals: about 19 times in 20 the value should land inside them, if the "
                        "assumptions hold. Past performance does not guarantee future returns."),
    }


async def forecast_portfolio_async(holdings: list[Holding], today: date, years: int = 10) -> dict:
    return await asyncio.to_thread(forecast_portfolio, holdings, today, years)


async def summary_async(holdings: list[Holding], today: date) -> list[dict]:
    return await asyncio.to_thread(lambda: [summary(h, today) for h in holdings])
