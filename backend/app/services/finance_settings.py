"""Household money assumptions set by admins: inflation and expected yearly returns per investment type.

Defaults are conservative long-run estimates for India (always labelled as assumptions in the app).
Only the values an admin changed are stored; everything else falls back to the default.
"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationFailed
from app.core.timeutils import utcnow
from app.ml import investment_forecast as fc
from app.models.investment import INVESTMENT_LABELS, InvestmentType
from app.services import audit_service
from app.services.rbac_service import AuthContext

DEFAULT_INFLATION_PCT = 6.0  # long-run Indian consumer-price inflation (RBI target band 2-6 %)


def default_rates() -> dict[str, float]:
    out = {t: round(g * 100, 2) for t, (g, _s, _l) in fc.PRIORS.items()}
    out.update(fc.TYPICAL_RATES)
    return out


async def _row(db: AsyncSession, household_id: int):
    from app.services.ml_service import get_settings_row

    return await get_settings_row(db, household_id)


async def custom_rates(db: AsyncSession, household_id: int) -> dict[str, float]:
    s = await _row(db, household_id)
    return {k: float(v) for k, v in (s.return_rates or {}).items()}


async def inflation_pct(db: AsyncSession, household_id: int) -> float:
    s = await _row(db, household_id)
    return float(s.inflation_pct) if s.inflation_pct is not None else DEFAULT_INFLATION_PCT


async def get(db: AsyncSession, household_id: int) -> dict:
    s = await _row(db, household_id)
    custom = {k: float(v) for k, v in (s.return_rates or {}).items()}
    defaults = default_rates()
    rates = []
    for t in InvestmentType:
        if t.value not in defaults:
            continue
        rates.append({"type": t.value, "label": INVESTMENT_LABELS[t][0], "icon": INVESTMENT_LABELS[t][1],
                      "default_pct": defaults[t.value], "pct": custom.get(t.value, defaults[t.value]),
                      "custom": t.value in custom})
    return {"inflation_pct": float(s.inflation_pct) if s.inflation_pct is not None else DEFAULT_INFLATION_PCT,
            "inflation_default_pct": DEFAULT_INFLATION_PCT, "inflation_custom": s.inflation_pct is not None,
            "rates": rates}


async def update(db: AsyncSession, ctx: AuthContext, *, inflation: Decimal | None, inflation_reset: bool,
                 rates: dict[str, Decimal | None] | None, ip: str = "") -> dict:
    s = await _row(db, ctx.household_id)
    before = {"inflation_pct": str(s.inflation_pct), "return_rates": s.return_rates}
    if inflation_reset:
        s.inflation_pct = None
    elif inflation is not None:
        s.inflation_pct = inflation
    if rates:
        defaults = default_rates()
        custom = dict(s.return_rates or {})
        for code, pct in rates.items():
            if code not in defaults:
                raise ValidationFailed(f"Unknown investment type: {code}.")
            if pct is None or float(pct) == defaults[code]:
                custom.pop(code, None)  # back to the default
            else:
                custom[code] = float(pct)
        s.return_rates = custom or None
    s.updated_by_id, s.updated_at = ctx.user.id, utcnow()
    audit_service.log(db, "finance.assumptions_update", actor=ctx.user, ip=ip,
                      details={"before": before, "after": {"inflation_pct": str(s.inflation_pct),
                                                           "return_rates": s.return_rates}})
    await db.commit()
    return await get(db, ctx.household_id)


def real_value(nominal: float, years: float, inflation: float) -> float:
    """Value in today's money: what the future amount can buy at today's prices."""
    return nominal / (1 + inflation / 100) ** years


def real_change_pct(nominal_pct: float, inflation: float) -> float:
    """Increase after removing inflation (Fisher): (1+n)/(1+i) - 1."""
    return ((1 + nominal_pct / 100) / (1 + inflation / 100) - 1) * 100
