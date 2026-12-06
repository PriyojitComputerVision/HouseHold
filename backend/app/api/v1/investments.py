"""Investments API. guard() enforces RBAC + household-level ABAC on every route;
record-level ABAC (owner / creator / investments.manage) is applied in the service."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, field_validator

from app.api.deps import DB, client_ip
from app.api.guards import ADMIN_UP, guard
from app.api.v1.serializers import jsonable
from app.models.investment import Compounding, ContributionFrequency, InvestmentType, TxnKind
from app.services import finance_settings, investment_service
from app.services.rbac_service import AuthContext

router = APIRouter(prefix="/investments", tags=["investments"])
MAX = Decimal("10000000000")  # ₹1,000 crore


class InvestmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    type: InvestmentType
    institution: str | None = Field(default=None, max_length=120)
    reference: str | None = Field(default=None, max_length=60, description="Policy / folio / account number (stored encrypted)")
    start_date: date
    maturity_date: date | None = None
    interest_rate: Decimal | None = Field(default=None, ge=0, le=50, decimal_places=3)
    compounding: Compounding = Compounding.YEARLY
    contribution_amount: Decimal | None = Field(default=None, ge=0, le=MAX, decimal_places=2)
    contribution_frequency: ContributionFrequency = ContributionFrequency.NONE
    sum_assured: Decimal | None = Field(default=None, ge=0, le=MAX, decimal_places=2)
    expected_maturity_value: Decimal | None = Field(default=None, ge=0, le=MAX, decimal_places=2)
    units: Decimal | None = Field(default=None, ge=0, decimal_places=4)
    notes: str | None = Field(default=None, max_length=1000)
    owner_id: int | None = None
    opening_amount: Decimal | None = Field(default=None, gt=0, le=MAX, decimal_places=2,
                                           description="Amount invested on the start date (creates a contribution)")
    current_value: Decimal | None = Field(default=None, ge=0, le=MAX, decimal_places=2,
                                          description="Today's value, if known (creates a valuation)")
    invested_so_far: Decimal | None = Field(default=None, gt=0, le=MAX, decimal_places=2,
                                            description="Total paid in up to today, when individual payments "
                                                        "are not known (spread over the regular payment dates)")
    paid_regularly_since_start: bool = Field(default=False, description="Fill in the regular payment for every "
                                                                        "past due date since the start date")

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("Name is required")
        return v


class InvestmentPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    type: InvestmentType | None = None
    institution: str | None = Field(default=None, max_length=120)
    reference: str | None = Field(default=None, max_length=60)
    start_date: date | None = None
    maturity_date: date | None = None
    interest_rate: Decimal | None = Field(default=None, ge=0, le=50, decimal_places=3)
    compounding: Compounding | None = None
    contribution_amount: Decimal | None = Field(default=None, ge=0, le=MAX, decimal_places=2)
    contribution_frequency: ContributionFrequency | None = None
    sum_assured: Decimal | None = Field(default=None, ge=0, le=MAX, decimal_places=2)
    expected_maturity_value: Decimal | None = Field(default=None, ge=0, le=MAX, decimal_places=2)
    units: Decimal | None = Field(default=None, ge=0, decimal_places=4)
    notes: str | None = Field(default=None, max_length=1000)
    is_active: bool | None = None
    owner_id: int | None = None
    # Redo the past payments from the start date (replaces earlier contributions):
    rebuild_history: bool = False
    opening_amount: Decimal | None = Field(default=None, gt=0, le=MAX, decimal_places=2)
    invested_so_far: Decimal | None = Field(default=None, gt=0, le=MAX, decimal_places=2)
    paid_regularly_since_start: bool = False


class TransactionIn(BaseModel):
    txn_date: date
    kind: TxnKind
    amount: Decimal = Field(gt=0, le=MAX, decimal_places=2)
    units: Decimal | None = Field(default=None, ge=0, decimal_places=4)
    notes: str | None = Field(default=None, max_length=300)


class ValuationIn(BaseModel):
    as_of: date
    value: Decimal = Field(ge=0, le=MAX, decimal_places=2)


View = guard("investment", "list")
Create = guard("investment", "create")


@router.get("/types")
async def types(db: DB, ctx: AuthContext = View):
    return investment_service.types_catalog(await finance_settings.custom_rates(db, ctx.household_id))


class AssumptionsIn(BaseModel):
    inflation_pct: Decimal | None = Field(default=None, ge=0, le=30, decimal_places=2)
    reset_inflation: bool = False
    # {"NPS": 10, "MUTUAL_FUND": 12, ...}; null puts a type back to its default
    rates: dict[str, Decimal | None] | None = None

    @field_validator("rates")
    @classmethod
    def _rates(cls, v):
        for pct in (v or {}).values():
            if pct is not None and not (Decimal("-20") <= pct <= Decimal("40")):
                raise ValueError("Expected returns must be between -20% and 40% a year")
        return v


@router.get("/assumptions")
async def get_assumptions(db: DB, ctx: AuthContext = guard("finance_assumptions", "view", roles=ADMIN_UP)):
    """Admins: inflation and expected yearly returns used in forecasts (defaults are labelled estimates)."""
    return await finance_settings.get(db, ctx.household_id)


@router.put("/assumptions")
async def put_assumptions(body: AssumptionsIn, request: Request, db: DB,
                          ctx: AuthContext = guard("finance_assumptions", "edit", roles=ADMIN_UP)):
    return await finance_settings.update(db, ctx, inflation=body.inflation_pct, inflation_reset=body.reset_inflation,
                                         rates=body.rates, ip=client_ip(request))


@router.get("/portfolio")
async def portfolio(db: DB, ctx: AuthContext = View):
    """Totals, gain, XIRR, allocation by type and owner, upcoming maturities/contributions."""
    return jsonable(await investment_service.portfolio(db, ctx))


@router.get("/forecast")
async def forecast(db: DB, years: int = Query(10, ge=1, le=60), until_age: int | None = Query(None, ge=1, le=110),
                   ctx: AuthContext = View):
    """Per-holding and portfolio projections with 95% intervals and backtest losses.
    ``until_age`` projects until the signed-in person reaches that age (needs their date of birth)."""
    return jsonable(await investment_service.forecast(db, ctx, years, until_age))


@router.get("")
async def list_investments(db: DB, include_closed: bool = False, ctx: AuthContext = View):
    return jsonable(await investment_service.list_out(db, ctx, include_closed))


@router.post("", status_code=201)
async def create_investment(body: InvestmentIn, request: Request, db: DB, ctx: AuthContext = Create):
    inv = await investment_service.create(db, ctx, body.model_dump(), ip=client_ip(request))
    return jsonable(await investment_service.get_out(db, ctx, inv.id))


@router.get("/{inv_id}")
async def get_investment(inv_id: int, db: DB, ctx: AuthContext = View):
    return jsonable(await investment_service.get_out(db, ctx, inv_id))


@router.patch("/{inv_id}")
async def update_investment(inv_id: int, body: InvestmentPatch, request: Request, db: DB, ctx: AuthContext = View):
    await investment_service.update(db, ctx, inv_id, body.model_dump(exclude_unset=True), ip=client_ip(request))
    return jsonable(await investment_service.get_out(db, ctx, inv_id))


@router.delete("/{inv_id}")
async def delete_investment(inv_id: int, request: Request, db: DB, ctx: AuthContext = View):
    await investment_service.delete(db, ctx, inv_id, ip=client_ip(request))
    return {"message": "Investment removed."}


@router.post("/{inv_id}/transactions", status_code=201)
async def add_transaction(inv_id: int, body: TransactionIn, request: Request, db: DB, ctx: AuthContext = View):
    await investment_service.add_transaction(db, ctx, inv_id, txn_date=body.txn_date, kind=body.kind,
                                             amount=body.amount, units=body.units, notes=body.notes,
                                             ip=client_ip(request))
    return jsonable(await investment_service.get_out(db, ctx, inv_id))


class TransactionPatch(BaseModel):
    txn_date: date | None = None
    kind: TxnKind | None = None
    amount: Decimal | None = Field(default=None, gt=0, le=MAX, decimal_places=2)
    notes: str | None = Field(default=None, max_length=300)


@router.patch("/transactions/{txn_id}")
async def update_transaction(txn_id: int, body: TransactionPatch, request: Request, db: DB, ctx: AuthContext = View):
    inv = await investment_service.update_transaction(db, ctx, txn_id, body.model_dump(exclude_unset=True, exclude_none=True),
                                                      ip=client_ip(request))
    return jsonable(await investment_service.get_out(db, ctx, inv.id))


@router.delete("/{inv_id}/transactions")
async def delete_all_transactions(inv_id: int, request: Request, db: DB, ctx: AuthContext = View):
    n = await investment_service.delete_all_transactions(db, ctx, inv_id, ip=client_ip(request))
    return {"message": f"{n} entries removed.", "removed": n}


@router.delete("/transactions/{txn_id}")
async def delete_transaction(txn_id: int, request: Request, db: DB, ctx: AuthContext = View):
    await investment_service.delete_transaction(db, ctx, txn_id, ip=client_ip(request))
    return {"message": "Entry removed."}


@router.put("/{inv_id}/valuations")
async def set_valuation(inv_id: int, body: ValuationIn, request: Request, db: DB, ctx: AuthContext = View):
    await investment_service.set_valuation(db, ctx, inv_id, as_of=body.as_of, value=body.value, ip=client_ip(request))
    return jsonable(await investment_service.get_out(db, ctx, inv_id))


@router.delete("/valuations/{val_id}")
async def delete_valuation(val_id: int, request: Request, db: DB, ctx: AuthContext = View):
    await investment_service.delete_valuation(db, ctx, val_id, ip=client_ip(request))
    return {"message": "Valuation removed."}
