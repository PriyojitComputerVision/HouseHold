"""Budgets, recurring expenses and analytics. RBAC+ABAC via guard()."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, Field, model_validator

from app.api.deps import DB, client_ip
from app.api.guards import ADMIN_UP, guard
from app.api.v1.serializers import jsonable
from app.core.timeutils import today
from app.models.enums import Frequency, PaymentMethod, Perm
from app.services import analytics_service, budget_service, recurring_service
from app.services.analytics_service import Filters
from app.services.rbac_service import AuthContext

# ------------------------------------------------------------------ budgets
budgets_router = APIRouter(prefix="/budgets", tags=["budgets"])
BudgetManage = guard("budget", "manage", roles=ADMIN_UP, perm=Perm.BUDGETS_MANAGE)


class BudgetIn(BaseModel):
    year: int = Field(ge=2000, le=2100)
    month: int = Field(ge=1, le=12)
    category_id: int | None = None
    amount: Decimal = Field(ge=0, le=Decimal("100000000"), decimal_places=2)
    alert_thresholds: list[int] | None = None


class BudgetAdjustIn(BaseModel):
    year: int = Field(ge=2000, le=2100)
    month: int = Field(ge=1, le=12)
    percent: Decimal = Field(ge=Decimal("-99"), le=Decimal("500"))
    category_id: int | None = None
    all_scopes: bool = False


class MonthIn(BaseModel):
    year: int = Field(ge=2000, le=2100)
    month: int = Field(ge=1, le=12)


@budgets_router.get("")
async def budget_status(db: DB, year: int | None = None, month: int | None = None,
                        ctx: AuthContext = guard("budget", "view")):
    t = today()
    return jsonable(await budget_service.status(db, ctx.household_id, year or t.year, month or t.month))


@budgets_router.get("/history")
async def budget_history(db: DB, months: int = Query(12, ge=1, le=36), ctx: AuthContext = guard("budget", "view")):
    return jsonable(await budget_service.history(db, ctx.household_id, months))


@budgets_router.put("")
async def set_budget(body: BudgetIn, request: Request, db: DB, ctx: AuthContext = BudgetManage):
    b = await budget_service.upsert(db, ctx, year=body.year, month=body.month, category_id=body.category_id,
                                    amount=body.amount, alert_thresholds=body.alert_thresholds, ip=client_ip(request))
    await budget_service.check_alerts(db, ctx.household_id, body.year, body.month)
    await db.commit()
    return jsonable({"id": b.id, "year": b.year, "month": b.month, "category_id": b.category_id, "amount": b.amount,
                     "alert_thresholds": b.alert_thresholds})


@budgets_router.post("/adjust")
async def adjust_budget(body: BudgetAdjustIn, request: Request, db: DB, ctx: AuthContext = BudgetManage):
    """Increase (+%) or decrease (-%) budgets for a month."""
    res = await budget_service.adjust_by_percent(db, ctx, year=body.year, month=body.month, percent=body.percent,
                                                 category_id=body.category_id, all_scopes=body.all_scopes,
                                                 ip=client_ip(request))
    return jsonable(res)


@budgets_router.post("/copy-previous")
async def copy_previous(body: MonthIn, request: Request, db: DB, ctx: AuthContext = BudgetManage):
    n = await budget_service.copy_previous(db, ctx, body.year, body.month, ip=client_ip(request))
    return {"copied": n}


@budgets_router.delete("/{budget_id}")
async def delete_budget(budget_id: int, request: Request, db: DB, ctx: AuthContext = BudgetManage):
    await budget_service.delete(db, ctx, budget_id, ip=client_ip(request))
    return {"message": "Budget removed."}


# ------------------------------------------------------------------ recurring
recurring_router = APIRouter(prefix="/recurring-expenses", tags=["recurring"])
RecManage = guard("recurring", "manage", roles=ADMIN_UP, perm=Perm.EXPENSES_MANAGE)


class RecurringIn(BaseModel):
    description: str = Field(min_length=1, max_length=200)
    amount: Decimal = Field(gt=0, le=Decimal("100000000"), decimal_places=2)
    category_id: int
    subcategory_id: int | None = None
    payment_method: PaymentMethod = PaymentMethod.CASH
    paid_by_id: int | None = None
    frequency: Frequency
    start_date: date
    end_date: date | None = None
    auto_create: bool = True
    tags: list[str] | None = None

    @model_validator(mode="after")
    def _dates(self):
        if self.end_date and self.end_date < self.start_date:
            raise ValueError("End date must be after the start date")
        return self


class RecurringPatch(BaseModel):
    description: str | None = Field(default=None, min_length=1, max_length=200)
    amount: Decimal | None = Field(default=None, gt=0, le=Decimal("100000000"), decimal_places=2)
    category_id: int | None = None
    subcategory_id: int | None = None
    payment_method: PaymentMethod | None = None
    paid_by_id: int | None = None
    frequency: Frequency | None = None
    start_date: date | None = None
    end_date: date | None = None
    auto_create: bool | None = None
    is_active: bool | None = None
    # After correcting the first date or how often: remove the expenses this rule already added
    # and add them again on the new dates (otherwise they are kept and the schedule continues).
    redo_added_expenses: bool = False


@recurring_router.get("")
async def list_recurring(db: DB, ctx: AuthContext = guard("recurring", "view")):
    return jsonable([recurring_service.to_out(r) for r in await recurring_service.list_rules(db, ctx.household_id)])


@recurring_router.get("/upcoming")
async def upcoming(db: DB, days: int = Query(45, ge=1, le=366), ctx: AuthContext = guard("recurring", "view")):
    return jsonable(await recurring_service.upcoming(db, ctx.household_id, days))


@recurring_router.post("", status_code=201)
async def create_recurring(body: RecurringIn, request: Request, db: DB, ctx: AuthContext = RecManage):
    r = await recurring_service.create(db, ctx, body.model_dump(), ip=client_ip(request))
    return jsonable(recurring_service.to_out(r))


@recurring_router.patch("/{rule_id}")
async def update_recurring(rule_id: int, body: RecurringPatch, request: Request, db: DB, ctx: AuthContext = RecManage):
    r = await recurring_service.update(db, ctx, rule_id, body.model_dump(exclude_unset=True), ip=client_ip(request))
    return jsonable(recurring_service.to_out(r))


class AmountChangeIn(BaseModel):
    effective_from: date
    amount: Decimal = Field(gt=0, le=Decimal("100000000"), decimal_places=2)
    update_added: bool = False  # also change expenses already added on or after the date


@recurring_router.get("/yearly")
async def recurring_yearly(db: DB, ctx: AuthContext = guard("recurring", "view")):
    """Year-by-year recurring cost and its increase; admins also get the increase after inflation."""
    from app.services import finance_settings

    infl = await finance_settings.inflation_pct(db, ctx.household_id) if ctx.has(Perm.USERS_MANAGE) else None
    return jsonable(await recurring_service.yearly(db, ctx.household_id, infl))


@recurring_router.post("/{rule_id}/amount-changes")
async def add_amount_change(rule_id: int, body: AmountChangeIn, request: Request, db: DB, ctx: AuthContext = RecManage):
    r = await recurring_service.change_amount(db, ctx, rule_id, effective_from=body.effective_from, amount=body.amount,
                                              update_added=body.update_added, ip=client_ip(request))
    return jsonable(recurring_service.to_out(r))


@recurring_router.delete("/{rule_id}/amount-changes/{effective_from}")
async def remove_amount_change(rule_id: int, effective_from: date, request: Request, db: DB,
                               ctx: AuthContext = RecManage):
    r = await recurring_service.remove_amount_change(db, ctx, rule_id, effective_from, ip=client_ip(request))
    return jsonable(recurring_service.to_out(r))


@recurring_router.delete("/{rule_id}")
async def delete_recurring(rule_id: int, request: Request, db: DB, ctx: AuthContext = RecManage):
    await recurring_service.delete(db, ctx, rule_id, ip=client_ip(request))
    return {"message": "Recurring expense stopped."}


@recurring_router.post("/generate")
async def generate_now(db: DB, ctx: AuthContext = RecManage):
    n = await recurring_service.generate_due(db, ctx.household_id)
    return {"created": n}


# ------------------------------------------------------------------ analytics
analytics_router = APIRouter(prefix="/analytics", tags=["analytics"])
AnalyticsView = guard("analytics", "view")


def _filters(year, month, date_from, date_to, category_id, member_id, payment_method) -> Filters:
    return Filters(year=year, month=month, date_from=date_from, date_to=date_to, category_ids=category_id,
                   member_ids=member_id, payment_methods=payment_method)


@analytics_router.get("/dashboard")
async def dashboard(db: DB, year: int | None = None, month: int | None = Query(None, ge=1, le=12),
                    date_from: date | None = None, date_to: date | None = None,
                    category_id: Annotated[list[int] | None, Query()] = None,
                    member_id: Annotated[list[int] | None, Query()] = None,
                    payment_method: Annotated[list[str] | None, Query()] = None,
                    ctx: AuthContext = AnalyticsView):
    f = _filters(year, month, date_from, date_to, category_id, member_id, payment_method)
    return jsonable(await analytics_service.dashboard(db, ctx.household_id, f))


@analytics_router.get("/monthly")
async def monthly(db: DB, year: int | None = None, month: int | None = Query(None, ge=1, le=12),
                  category_id: Annotated[list[int] | None, Query()] = None,
                  member_id: Annotated[list[int] | None, Query()] = None,
                  payment_method: Annotated[list[str] | None, Query()] = None,
                  ctx: AuthContext = AnalyticsView):
    t = today()
    f = _filters(None, None, None, None, category_id, member_id, payment_method)
    return jsonable(await analytics_service.monthly_sheet(db, ctx.household_id, year or t.year, month or t.month, f))


@analytics_router.get("/months")
async def months(db: DB, ctx: AuthContext = AnalyticsView):
    return jsonable(await analytics_service.months_with_data(db, ctx.household_id))


@analytics_router.get("/categories")
async def categories(db: DB, months: int = Query(12, ge=2, le=36), ctx: AuthContext = AnalyticsView):
    return jsonable(await analytics_service.category_trends(db, ctx.household_id, months))


@analytics_router.get("/members")
async def members(db: DB, year: int | None = None, month: int | None = Query(None, ge=1, le=12),
                  date_from: date | None = None, date_to: date | None = None, ctx: AuthContext = AnalyticsView):
    f = _filters(year, month, date_from, date_to, None, None, None)
    return jsonable(await analytics_service.member_summary(db, ctx.household_id, f))


class HistoryStartIn(BaseModel):
    history_start: date | None = None  # any day in the month; None = use all history
    # Individual months to ignore ("YYYY-MM"); leave out to keep the current list.
    ignored_months: list[Annotated[str, Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]] | None = Field(default=None, max_length=120)


@analytics_router.get("/history-start")
async def get_history_start(db: DB, ctx: AuthContext = AnalyticsView):
    from app.ml.dataset import history_start, ignored_months

    skip = await ignored_months(db, ctx.household_id)
    return jsonable({"history_start": await history_start(db, ctx.household_id),
                     "ignored_months": sorted(f"{y}-{m:02d}" for y, m in skip)})


@analytics_router.put("/history-start")
async def set_history_start(body: HistoryStartIn, request: Request, db: DB,
                            ctx: AuthContext = guard("history_start", "edit", roles=ADMIN_UP)):
    """Admins: ignore the months before tracking really started, and/or individual months (forecasts,
    training, tips, trend charts). The expenses themselves are kept and still appear in lists and reports."""
    from app.core.errors import ValidationFailed
    from app.core.timeutils import utcnow
    from app.services import audit_service, ml_service

    s = await ml_service.get_settings_row(db, ctx.household_id)
    before = {"history_start": str(s.history_start), "ignored_months": s.ignored_months}
    if "history_start" in body.model_fields_set:
        start = body.history_start.replace(day=1) if body.history_start else None
        if start and start > today():
            raise ValidationFailed("The month to count from cannot be in the future.")
        s.history_start = start
    if body.ignored_months is not None:
        now = f"{today():%Y-%m}"
        if any(m > now for m in body.ignored_months):
            raise ValidationFailed("Only past or current months can be ignored.")
        s.ignored_months = sorted(set(body.ignored_months)) or None
    s.updated_by_id, s.updated_at = ctx.user.id, utcnow()
    audit_service.log(db, "analytics.history_start", actor=ctx.user, ip=client_ip(request),
                      details={"before": before, "after": {"history_start": str(s.history_start),
                                                           "ignored_months": s.ignored_months}})
    await db.commit()
    return jsonable({"history_start": s.history_start, "ignored_months": s.ignored_months or []})
