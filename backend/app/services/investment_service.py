"""Investments: CRUD with record-level ABAC, transactions, valuations, portfolio
summary and forecast. Every household member can see the household's investments;
only the owner/creator or someone with investments.manage can change one."""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound, ValidationFailed
from app.core.timeutils import today, utcnow
from app.ml import investment_forecast as fc
from app.models import Investment, InvestmentTransaction, InvestmentValuation, User
from app.models.investment import FIXED_RATE_TYPES, INVESTMENT_LABELS, InvestmentType
from app.repositories import user_repository as users
from app.services import abac_service, audit_service, notification_service
from app.services.abac_service import Resource
from app.services.rbac_service import AuthContext

EDITABLE = ("name", "type", "institution", "start_date", "maturity_date", "interest_rate", "compounding",
            "contribution_amount", "contribution_frequency", "sum_assured", "expected_maturity_value", "units",
            "notes", "is_active", "owner_id")


def _resource(inv: Investment) -> Resource:
    return Resource(type="investment", household_id=inv.household_id, owner_id=inv.owner_id,
                    secondary_owner_id=inv.created_by_id)


async def _get(db: AsyncSession, ctx: AuthContext, inv_id: int, action: str) -> Investment:
    inv = await db.get(Investment, inv_id)
    if inv is None or inv.deleted_at is not None:
        raise NotFound("Investment not found.")
    abac_service.authorize(ctx, _resource(inv), action, hide=True)
    return inv


async def _check_owner(db: AsyncSession, ctx: AuthContext, owner_id: int | None) -> None:
    if owner_id is None:
        return
    owner = await db.get(User, owner_id)
    if owner is None or owner.household_id != ctx.household_id:
        raise ValidationFailed("The owner must be a member of your household.")


def _validate(data: dict) -> None:
    if data.get("maturity_date") and data.get("start_date") and data["maturity_date"] < data["start_date"]:
        raise ValidationFailed("Maturity date must be after the start date.")


def to_holding(inv: Investment) -> fc.Holding:
    return fc.Holding(
        id=inv.id, name=inv.name, type=inv.type, start_date=inv.start_date, maturity_date=inv.maturity_date,
        rate=float(inv.interest_rate) if inv.interest_rate is not None else None, compounding=inv.compounding,
        contribution=float(inv.contribution_amount or 0), contribution_frequency=inv.contribution_frequency,
        expected_maturity_value=float(inv.expected_maturity_value) if inv.expected_maturity_value else None,
        flows=[(t.txn_date, t.kind, float(t.amount)) for t in inv.transactions],
        valuations=[(v.as_of, float(v.value)) for v in inv.valuations], is_active=inv.is_active)


def to_out(inv: Investment, ctx: AuthContext, summary: dict | None = None, names: dict | None = None,
           detailed: bool = False) -> dict:
    label, icon = INVESTMENT_LABELS.get(InvestmentType(inv.type), (inv.type, "💼"))
    out = {
        "id": inv.id, "name": inv.name, "type": inv.type, "type_label": label, "icon": icon,
        "kind": "fixed" if inv.type in FIXED_RATE_TYPES else "market",
        "institution": inv.institution, "reference": inv.reference, "start_date": inv.start_date,
        "maturity_date": inv.maturity_date, "interest_rate": inv.interest_rate, "compounding": inv.compounding,
        "contribution_amount": inv.contribution_amount, "contribution_frequency": inv.contribution_frequency,
        "sum_assured": inv.sum_assured, "expected_maturity_value": inv.expected_maturity_value, "units": inv.units,
        "notes": inv.notes, "is_active": inv.is_active, "owner_id": inv.owner_id,
        "owner_name": (names or {}).get(inv.owner_id), "created_at": inv.created_at,
        "can_edit": abac_service.is_allowed(ctx, _resource(inv), "edit"),
        "summary": summary or fc.summary(to_holding(inv), today()),
    }
    if detailed:
        out["transactions"] = [{"id": t.id, "date": t.txn_date, "kind": t.kind, "amount": t.amount, "units": t.units,
                                "notes": t.notes} for t in sorted(inv.transactions, key=lambda t: (t.txn_date, t.id), reverse=True)]
        out["valuations"] = [{"id": v.id, "as_of": v.as_of, "value": v.value}
                             for v in sorted(inv.valuations, key=lambda v: v.as_of, reverse=True)]
    return out


async def _names(db: AsyncSession, household_id: int) -> dict:
    return {u.id: u.full_name for u in await users.household_users(db, household_id)}


async def list_investments(db: AsyncSession, ctx: AuthContext, include_closed: bool = False) -> list[Investment]:
    abac_service.authorize(ctx, Resource(type="investment", household_id=ctx.household_id), "list")
    stmt = select(Investment).where(Investment.household_id == ctx.household_id, Investment.deleted_at.is_(None))
    if not include_closed:
        stmt = stmt.where(Investment.is_active.is_(True))
    return list(await db.scalars(stmt.order_by(Investment.type, Investment.name)))


async def list_out(db: AsyncSession, ctx: AuthContext, include_closed: bool = False) -> list[dict]:
    rows = await list_investments(db, ctx, include_closed)
    sums = await fc.summary_async([to_holding(i) for i in rows], today())
    names = await _names(db, ctx.household_id)
    return [to_out(i, ctx, s, names) for i, s in zip(rows, sums, strict=True)]


async def get_out(db: AsyncSession, ctx: AuthContext, inv_id: int) -> dict:
    inv = await _get(db, ctx, inv_id, "view")
    return to_out(inv, ctx, names=await _names(db, ctx.household_id), detailed=True)


async def create(db: AsyncSession, ctx: AuthContext, data: dict, ip: str = "") -> Investment:
    abac_service.authorize(ctx, Resource(type="investment", household_id=ctx.household_id), "create")
    _validate(data)
    owner_id = data.pop("owner_id", None) or ctx.user.id
    await _check_owner(db, ctx, owner_id)
    reference = data.pop("reference", None)
    opening = data.pop("opening_amount", None)
    current = data.pop("current_value", None)
    inv = Investment(household_id=ctx.household_id, created_by_id=ctx.user.id, owner_id=owner_id, **data)
    inv.reference = reference
    db.add(inv)
    await db.flush()
    if opening:
        db.add(InvestmentTransaction(investment_id=inv.id, household_id=inv.household_id, txn_date=inv.start_date,
                                     kind="CONTRIBUTION", amount=opening, notes="Opening amount",
                                     created_by_id=ctx.user.id))
    if current is not None:
        db.add(InvestmentValuation(investment_id=inv.id, household_id=inv.household_id, as_of=today(),
                                   value=current, created_by_id=ctx.user.id))
    audit_service.log(db, "investment.create", actor=ctx.user, entity_type="investment", entity_id=inv.id,
                      details={"type": inv.type, "name": inv.name}, ip=ip)
    await notification_service.notify_approvers(
        db, ctx.household_id, "investment.added", f"{ctx.user.full_name} added an investment: {inv.name}",
        f"{INVESTMENT_LABELS[InvestmentType(inv.type)][0]}" + (f" · opening ₹{opening:,.2f}" if opening else ""),
        link="/investments.html")
    await db.commit()
    await db.refresh(inv, ["transactions", "valuations"])
    return inv


async def update(db: AsyncSession, ctx: AuthContext, inv_id: int, data: dict, ip: str = "") -> Investment:
    inv = await _get(db, ctx, inv_id, "edit")
    if "owner_id" in data:
        await _check_owner(db, ctx, data["owner_id"])
    merged = {"start_date": inv.start_date, "maturity_date": inv.maturity_date, **data}
    _validate(merged)
    if "reference" in data:
        inv.reference = data.pop("reference")
    for k, v in data.items():
        if k in EDITABLE:
            setattr(inv, k, v)
    audit_service.log(db, "investment.update", actor=ctx.user, entity_type="investment", entity_id=inv.id,
                      details={k: str(v) for k, v in data.items()}, ip=ip)
    await db.commit()
    await db.refresh(inv, ["transactions", "valuations"])
    return inv


async def delete(db: AsyncSession, ctx: AuthContext, inv_id: int, ip: str = "") -> None:
    inv = await _get(db, ctx, inv_id, "delete")
    inv.deleted_at = utcnow()
    audit_service.log(db, "investment.delete", actor=ctx.user, entity_type="investment", entity_id=inv.id,
                      details={"name": inv.name}, ip=ip)
    await db.commit()


async def add_transaction(db: AsyncSession, ctx: AuthContext, inv_id: int, *, txn_date: date, kind: str,
                          amount: Decimal, units: Decimal | None, notes: str | None, ip: str = "") -> Investment:
    inv = await _get(db, ctx, inv_id, "edit")
    if txn_date < inv.start_date:
        raise ValidationFailed("The date cannot be before the investment's start date.")
    if txn_date > today():
        raise ValidationFailed("The date cannot be in the future.")
    db.add(InvestmentTransaction(investment_id=inv.id, household_id=inv.household_id, txn_date=txn_date, kind=kind,
                                 amount=amount, units=units, notes=notes, created_by_id=ctx.user.id))
    audit_service.log(db, "investment.transaction_add", actor=ctx.user, entity_type="investment", entity_id=inv.id,
                      details={"kind": kind, "amount": str(amount), "date": str(txn_date)}, ip=ip)
    await db.commit()
    await db.refresh(inv, ["transactions", "valuations"])
    return inv


async def delete_transaction(db: AsyncSession, ctx: AuthContext, txn_id: int, ip: str = "") -> None:
    t = await db.get(InvestmentTransaction, txn_id)
    if t is None:
        raise NotFound("Entry not found.")
    inv = await _get(db, ctx, t.investment_id, "edit")
    await db.delete(t)
    audit_service.log(db, "investment.transaction_delete", actor=ctx.user, entity_type="investment", entity_id=inv.id,
                      details={"kind": t.kind, "amount": str(t.amount)}, ip=ip)
    await db.commit()


async def set_valuation(db: AsyncSession, ctx: AuthContext, inv_id: int, *, as_of: date, value: Decimal,
                        ip: str = "") -> Investment:
    inv = await _get(db, ctx, inv_id, "edit")
    if as_of > today():
        raise ValidationFailed("The valuation date cannot be in the future.")
    existing = await db.scalar(select(InvestmentValuation).where(InvestmentValuation.investment_id == inv.id,
                                                                 InvestmentValuation.as_of == as_of))
    if existing:
        existing.value = value
    else:
        db.add(InvestmentValuation(investment_id=inv.id, household_id=inv.household_id, as_of=as_of, value=value,
                                   created_by_id=ctx.user.id))
    audit_service.log(db, "investment.valuation", actor=ctx.user, entity_type="investment", entity_id=inv.id,
                      details={"as_of": str(as_of), "value": str(value)}, ip=ip)
    await db.commit()
    await db.refresh(inv, ["transactions", "valuations"])
    return inv


async def delete_valuation(db: AsyncSession, ctx: AuthContext, val_id: int, ip: str = "") -> None:
    v = await db.get(InvestmentValuation, val_id)
    if v is None:
        raise NotFound("Valuation not found.")
    inv = await _get(db, ctx, v.investment_id, "edit")
    await db.delete(v)
    audit_service.log(db, "investment.valuation_delete", actor=ctx.user, entity_type="investment", entity_id=inv.id,
                      details={"as_of": str(v.as_of)}, ip=ip)
    await db.commit()


async def portfolio(db: AsyncSession, ctx: AuthContext) -> dict:
    rows = await list_investments(db, ctx, include_closed=True)
    holdings = [to_holding(i) for i in rows]
    t = today()
    sums = await fc.summary_async(holdings, t)
    by_type: dict = defaultdict(lambda: {"current_value": 0.0, "contributed": 0.0, "gain": 0.0, "count": 0})
    by_owner: dict = defaultdict(float)
    names = await _names(db, ctx.household_id)
    tot = {"contributed": 0.0, "withdrawn": 0.0, "income": 0.0, "current_value": 0.0, "gain": 0.0}
    cash = []
    for inv, h, s in zip(rows, holdings, sums, strict=True):
        b = by_type[inv.type]
        for k in ("current_value", "contributed", "gain"):
            b[k] += s[k]
        b["count"] += 1
        by_owner[names.get(inv.owner_id, "Unassigned")] += s["current_value"]
        for k in tot:
            tot[k] += s[k]
        cash += [(d, -a if k in ("CONTRIBUTION", "FEE") else a) for d, k, a in h.flows if d <= t]
        if s["current_value"] > 0:
            cash.append((t, s["current_value"]))
    upcoming = []
    for inv, h in zip(rows, holdings, strict=True):
        if inv.maturity_date and t <= inv.maturity_date and (inv.maturity_date - t).days <= 365:
            upcoming.append({"id": inv.id, "name": inv.name, "type": inv.type, "kind": "maturity", "date": inv.maturity_date})
        contrib = fc.future_contributions(h, t, 2)
        if contrib.any():
            nxt = int(next(i for i, v in enumerate(contrib) if v))
            upcoming.append({"id": inv.id, "name": inv.name, "type": inv.type, "kind": "contribution",
                             "date": fc.add_months(t, nxt), "amount": float(contrib[nxt])})
    upcoming.sort(key=lambda u: u["date"])
    total_value = tot["current_value"]
    return {
        "as_of": t, "count": len(rows), **{k: round(v, 2) for k, v in tot.items()},
        "gain_pct": round(tot["gain"] / tot["contributed"] * 100, 2) if tot["contributed"] else None,
        "xirr_pct": fc.xirr(cash),
        "by_type": sorted([{"type": k, "label": INVESTMENT_LABELS[InvestmentType(k)][0], "icon": INVESTMENT_LABELS[InvestmentType(k)][1],
                            **{kk: round(vv, 2) if isinstance(vv, float) else vv for kk, vv in v.items()},
                            "pct": round(v["current_value"] / total_value * 100, 1) if total_value else 0}
                           for k, v in by_type.items()], key=lambda x: -x["current_value"]),
        "by_owner": [{"label": k, "current_value": round(v, 2)} for k, v in sorted(by_owner.items(), key=lambda kv: -kv[1])],
        "upcoming": upcoming[:20],
    }


async def forecast(db: AsyncSession, ctx: AuthContext, years: int) -> dict:
    rows = await list_investments(db, ctx, include_closed=False)
    return await fc.forecast_portfolio_async([to_holding(i) for i in rows], today(), years)


def types_catalog() -> list[dict]:
    return [{"code": t.value, "label": INVESTMENT_LABELS[t][0], "icon": INVESTMENT_LABELS[t][1],
             "kind": "fixed" if t in FIXED_RATE_TYPES else "market"} for t in InvestmentType]
