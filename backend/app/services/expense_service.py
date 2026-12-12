"""Expense CRUD with household isolation, ABAC checks, duplicate warnings,
admin notifications and Google Sheets sync queueing."""

from __future__ import annotations

import csv
import io
import math
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import Date, DateTime, Select, String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.timeutils import month_bounds, utcnow
from app.database.sql import LIKE_ESCAPE, contains_pattern
from app.integrations.google_sheets import queue as sheets_queue
from app.models import Category, Expense, Subcategory, User
from app.models.enums import PaymentMethod, RoleCode, SyncOp, UserStatus
from app.repositories import user_repository as users
from app.schemas.expense import MAX_AMOUNT, ExpenseCreate, ExpenseQuery, ExpenseUpdate
from app.services import abac_service, audit_service, budget_service, category_service, notification_service
from app.services.abac_service import Resource
from app.services.rbac_service import AuthContext

SORT_FIELDS = {
    "expense_date": Expense.expense_date,
    "amount": Expense.amount,
    "description": func.lower(Expense.description),
    "created_at": Expense.created_at,
    "category": Expense.category_id,
    "payment_method": Expense.payment_method,
}


def resource(e: Expense) -> Resource:
    return Resource(type="expense", household_id=e.household_id, owner_id=e.created_by_id,
                    secondary_owner_id=e.paid_by_id)


def expense_code(e: Expense) -> str:
    return f"EXP-{e.id:06d}"


def to_out(e: Expense, ctx: AuthContext | None = None) -> dict:
    return {
        "id": e.id, "code": expense_code(e), "description": e.description, "amount": e.amount,
        "currency": e.currency, "expense_date": e.expense_date, "category_id": e.category_id,
        "category_name": e.category.name if e.category else "", "category_icon": e.category.icon if e.category else "",
        "category_color": e.category.color if e.category else "",
        "subcategory_id": e.subcategory_id, "subcategory_name": e.subcategory.name if e.subcategory else None,
        "payment_method": e.payment_method, "paid_by_id": e.paid_by_id,
        "paid_by_name": e.paid_by.full_name if e.paid_by else None, "created_by_id": e.created_by_id,
        "created_by_name": e.created_by.full_name if e.created_by else None, "notes": e.notes, "tags": e.tags,
        "is_recurring": e.is_recurring, "recurring_expense_id": e.recurring_expense_id,
        "receipts": list(e.receipts), "created_at": e.created_at, "updated_at": e.updated_at,
        "can_edit": abac_service.is_allowed(ctx, resource(e), "edit") if ctx else False,
    }


async def _validate_paid_by(db: AsyncSession, household_id: int, paid_by_id: int | None) -> None:
    if paid_by_id is None:
        return
    u = await users.get(db, paid_by_id)
    if u is None or u.household_id != household_id:
        raise ValidationFailed("'Paid by' must be a member of your household.", details=[{"field": "paid_by_id"}])


async def find_duplicates(db: AsyncSession, household_id: int, amount: Decimal, expense_date: date,
                          category_id: int, exclude_id: int | None = None) -> list[Expense]:
    stmt = select(Expense).where(Expense.household_id == household_id, Expense.deleted_at.is_(None),
                                 Expense.amount == amount, Expense.expense_date == expense_date,
                                 Expense.category_id == category_id)
    if exclude_id:
        stmt = stmt.where(Expense.id != exclude_id)
    return list((await db.scalars(stmt.limit(5))).unique())


async def get(db: AsyncSession, ctx: AuthContext, expense_id: int, action: str = "view") -> Expense:
    e = await db.get(Expense, expense_id)
    if e is None or e.deleted_at is not None:
        raise NotFound("Expense not found.")
    abac_service.authorize(ctx, resource(e), action, hide=True)
    return e


async def _admin_recipients(db: AsyncSession, household_id: int, exclude_user_id: int) -> list[User]:
    out = []
    for u in await users.household_users(db, household_id, active_only=True):
        if u.id != exclude_user_id and u.role in (RoleCode.ADMIN, RoleCode.SUPER_ADMIN):
            out.append(u)
    return out


def _fmt_inr(v: Decimal) -> str:
    return f"₹{v:,.2f}"


async def _notify_admins(db: AsyncSession, ctx: AuthContext, e: Expense, verb: str, extra: str = "") -> None:
    actor = ctx.user.full_name
    for admin in await _admin_recipients(db, e.household_id, ctx.user.id):
        await notification_service.notify(
            db, admin.id, f"expense.{verb}", f"{actor} {verb} {e.description} – {_fmt_inr(e.amount)}",
            f"{e.category.name if e.category else ''} · {e.expense_date.strftime('%d %b %Y')} · "
            f"{e.payment_method.replace('_', ' ').title()}{extra}",
            household_id=e.household_id, link=f"/expenses.html?month={e.expense_date:%Y-%m}&highlight={e.id}")


async def create(db: AsyncSession, ctx: AuthContext, data: ExpenseCreate, *, ip: str = "", recurring_id: int | None = None,
                 occurrence: date | None = None, notify: bool = True, commit: bool = True) -> Expense:
    hid = ctx.household_id
    cat, _ = await category_service.validate_for_expense(db, hid, data.category_id, data.subcategory_id)
    await _validate_paid_by(db, hid, data.paid_by_id)
    if not data.allow_duplicate:
        dups = await find_duplicates(db, hid, data.amount, data.expense_date, data.category_id)
        if dups:
            raise Conflict("A similar expense already exists (same date, category and amount). Save anyway?",
                           code="DUPLICATE_WARNING",
                           details=[{"id": d.id, "code": expense_code(d), "description": d.description,
                                     "amount": f"{d.amount:.2f}", "expense_date": d.expense_date.isoformat(),
                                     "created_by": d.created_by.full_name if d.created_by else None} for d in dups])
    e = Expense(household_id=hid, description=data.description, amount=data.amount, currency=data.currency,
                expense_date=data.expense_date, category_id=cat.id, subcategory_id=data.subcategory_id,
                payment_method=data.payment_method, paid_by_id=data.paid_by_id or ctx.user.id,
                created_by_id=ctx.user.id, updated_by_id=ctx.user.id, notes=data.notes, tags=data.tags,
                is_recurring=recurring_id is not None, recurring_expense_id=recurring_id, occurrence_date=occurrence)
    db.add(e)
    await db.flush()
    await db.refresh(e)
    audit_service.log(db, "expense.create", actor=ctx.user, household_id=hid, entity_type="expense", entity_id=e.id,
                      details={"amount": str(e.amount), "date": e.expense_date.isoformat(), "category": cat.name}, ip=ip)
    await sheets_queue.enqueue(db, hid, SyncOp.UPSERT, e.id, requested_by_id=ctx.user.id)
    if notify:
        await _notify_admins(db, ctx, e, "added")
        await budget_service.check_alerts(db, hid, e.expense_date.year, e.expense_date.month)
    if commit:
        await db.commit()
    return e


async def update(db: AsyncSession, ctx: AuthContext, expense_id: int, data: ExpenseUpdate, ip: str = "") -> Expense:
    e = await get(db, ctx, expense_id, "edit")
    changes = data.model_dump(exclude_unset=True, exclude={"clear_subcategory"})
    new_cat = changes.get("category_id", e.category_id)
    new_sub = None if data.clear_subcategory else changes.get("subcategory_id", e.subcategory_id)
    if "category_id" in changes and "subcategory_id" not in changes and not data.clear_subcategory:
        new_sub = None if new_cat != e.category_id else e.subcategory_id
    await category_service.validate_for_expense(db, e.household_id, new_cat, new_sub)
    if "paid_by_id" in changes:
        await _validate_paid_by(db, e.household_id, changes["paid_by_id"])
    before = {"amount": str(e.amount), "date": e.expense_date.isoformat(), "category_id": e.category_id,
              "description": e.description}
    old_amount = e.amount
    for key in ("description", "amount", "expense_date", "payment_method", "paid_by_id", "notes", "tags"):
        if key in changes and (changes[key] is not None or key in ("notes", "tags")):
            setattr(e, key, changes[key])
    e.category_id = new_cat
    e.subcategory_id = new_sub
    e.updated_by_id = ctx.user.id
    e.updated_at = utcnow()
    await db.flush()
    await db.refresh(e)
    audit_service.log(db, "expense.update", actor=ctx.user, household_id=e.household_id, entity_type="expense",
                      entity_id=e.id, details={"before": before, "changes": {k: str(v) for k, v in changes.items()}}, ip=ip)
    await sheets_queue.enqueue(db, e.household_id, SyncOp.UPSERT, e.id, requested_by_id=ctx.user.id)
    if e.amount != old_amount:
        await _notify_admins(db, ctx, e, "updated", f" · was {_fmt_inr(old_amount)}")
    await budget_service.check_alerts(db, e.household_id, e.expense_date.year, e.expense_date.month)
    await db.commit()
    return e


async def delete(db: AsyncSession, ctx: AuthContext, expense_id: int, ip: str = "") -> None:
    """Soft delete: the record is kept for history/audit but hidden everywhere."""
    e = await get(db, ctx, expense_id, "delete")
    e.deleted_at = utcnow()
    e.deleted_by_id = ctx.user.id
    audit_service.log(db, "expense.delete", actor=ctx.user, household_id=e.household_id, entity_type="expense",
                      entity_id=e.id, details={"amount": str(e.amount), "description": e.description}, ip=ip)
    await sheets_queue.enqueue(db, e.household_id, SyncOp.DELETE, e.id, requested_by_id=ctx.user.id)
    await db.commit()


async def duplicate(db: AsyncSession, ctx: AuthContext, expense_id: int, new_date: date | None, ip: str = "") -> Expense:
    src = await get(db, ctx, expense_id, "view")
    from app.core.timeutils import today

    data = ExpenseCreate(description=src.description, amount=src.amount, currency=src.currency,
                         expense_date=new_date or today(), category_id=src.category_id,
                         subcategory_id=src.subcategory_id, payment_method=src.payment_method,
                         paid_by_id=src.paid_by_id, notes=src.notes, tags=src.tags, allow_duplicate=True)
    return await create(db, ctx, data, ip=ip)


def _apply_filters(stmt: Select, household_id: int, q: ExpenseQuery) -> Select:
    stmt = stmt.where(Expense.household_id == household_id, Expense.deleted_at.is_(None))
    if q.year and q.month:
        start, end = month_bounds(q.year, q.month)
        stmt = stmt.where(Expense.expense_date.between(start, end))
    elif q.year:
        stmt = stmt.where(Expense.expense_date.between(date(q.year, 1, 1), date(q.year, 12, 31)))
    if q.date_from:
        stmt = stmt.where(Expense.expense_date >= q.date_from)
    if q.date_to:
        stmt = stmt.where(Expense.expense_date <= q.date_to)
    if q.category_id:
        stmt = stmt.where(Expense.category_id.in_(q.category_id))
    if q.paid_by_id:
        stmt = stmt.where(Expense.paid_by_id.in_(q.paid_by_id))
    if q.payment_method:
        stmt = stmt.where(Expense.payment_method.in_([p.value for p in q.payment_method]))
    if q.min_amount is not None:
        stmt = stmt.where(Expense.amount >= q.min_amount)
    if q.max_amount is not None:
        stmt = stmt.where(Expense.amount <= q.max_amount)
    if q.search:
        like, esc = contains_pattern(q.search), LIKE_ESCAPE
        stmt = stmt.where(or_(Expense.description.ilike(like, escape=esc), Expense.notes.ilike(like, escape=esc),
                              cast(Expense.tags, String).ilike(like, escape=esc),
                              Expense.category_id.in_(select(Category.id).where(
                                  Category.household_id == household_id, Category.name.ilike(like, escape=esc)))))
    return stmt


async def list_expenses(db: AsyncSession, ctx: AuthContext, q: ExpenseQuery) -> dict:
    hid = ctx.household_id
    base = _apply_filters(select(Expense), hid, q)
    total = await db.scalar(_apply_filters(select(func.count(Expense.id)), hid, q)) or 0
    total_amount = await db.scalar(_apply_filters(select(func.coalesce(func.sum(Expense.amount), 0)), hid, q))
    desc = q.sort.startswith("-")
    col = SORT_FIELDS.get(q.sort.lstrip("-"), Expense.expense_date)
    order = [col.desc() if desc else col.asc(), Expense.id.desc() if desc else Expense.id.asc()]
    groups = None
    if q.group_by:
        # Rows are ordered by group first so each group stays together across pages.
        payer = aliased(User)
        base = base.outerjoin(payer, payer.id == Expense.paid_by_id)
        group_order = _group_order(q, payer)
        order = [*group_order, *order]
        groups = await _group_totals(db, hid, q, payer, group_order)
    rows = (await db.scalars(base.order_by(*order).offset((q.page - 1) * q.page_size).limit(q.page_size))).unique()
    items = [to_out(e, ctx) for e in rows]
    out = {"items": items, "total": total, "page": q.page, "page_size": q.page_size,
           "pages": max(1, math.ceil(total / q.page_size)),
           "total_amount": f"{Decimal(total_amount or 0):.2f}"}
    if groups is not None:
        out["group_by"], out["groups"] = q.group_by, groups
    return out


def _group_key(group_by: str):
    """The value rows are grouped on: a date (the day, Monday of the week, 1st of the month or 1 January) or the payer's id."""
    if group_by == "contributor":
        return Expense.paid_by_id
    if group_by == "date":
        return Expense.expense_date
    # Weeks start on Monday (ISO), like the weekly totals in the monthly view.
    return cast(func.date_trunc(group_by, cast(Expense.expense_date, DateTime)), Date)


def _group_order(q: ExpenseQuery, payer) -> list:
    """Contributors A-Z; dates newest first, unless the list is sorted by date ascending."""
    if q.group_by == "contributor":
        return [func.lower(payer.full_name).asc().nulls_last(), Expense.paid_by_id.asc().nulls_last()]
    key = _group_key(q.group_by)
    return [key.asc() if q.sort == "expense_date" else key.desc()]


async def _group_totals(db: AsyncSession, household_id: int, q: ExpenseQuery, payer, group_order: list) -> list[dict]:
    key = _group_key(q.group_by).label("group_key")
    cols = [key, func.count(Expense.id), func.coalesce(func.sum(Expense.amount), 0)]
    if q.group_by == "contributor":
        cols.append(payer.full_name)
    stmt = _apply_filters(select(*cols), household_id, q).outerjoin(payer, payer.id == Expense.paid_by_id)
    stmt = stmt.group_by(*([key, payer.full_name] if q.group_by == "contributor" else [key]))
    if q.group_by == "contributor":
        stmt = stmt.order_by(*group_order)
    else:
        stmt = stmt.order_by(key.asc() if q.sort == "expense_date" else key.desc())
    groups = []
    for row in (await db.execute(stmt)).all():
        k, count, amount = row[0], row[1], Decimal(row[2] or 0)
        if q.group_by == "contributor":
            label = row[3] or "Unassigned"
        else:
            k = k.isoformat()
            label = k
        groups.append({"key": k, "label": label, "count": count, "amount": f"{amount:.2f}"})
    return groups


async def all_for_export(db: AsyncSession, household_id: int, q: ExpenseQuery) -> list[Expense]:
    stmt = _apply_filters(select(Expense), household_id, q).order_by(Expense.expense_date, Expense.id)
    return list((await db.scalars(stmt)).unique())


# ------------------------------------------------------------------ bulk import
DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y/%m/%d")


def _parse_date(raw: str) -> date:
    raw = raw.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Unrecognised date '{raw}' (use YYYY-MM-DD or DD-MM-YYYY)")


async def bulk_import(db: AsyncSession, ctx: AuthContext, content: bytes, *, skip_duplicates: bool = True,
                      ip: str = "") -> dict:
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValidationFailed("The file must be a UTF-8 encoded CSV.")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise ValidationFailed("The CSV file is empty.")
    fields = {f.strip().lower().replace(" ", "_"): f for f in reader.fieldnames}
    for required in ("date", "description", "amount", "category"):
        if required not in fields:
            raise ValidationFailed(f"Missing required column '{required}'. Required: date, description, amount, category.")
    hid = ctx.household_id
    cats = {c.name.lower(): c for c in await category_service.list_categories(db, hid, include_inactive=False)}
    subs = {(s.category_id, s.name.lower()): s for s in await db.scalars(
        select(Subcategory).join(Category).where(Category.household_id == hid))}
    members = {}
    for u in await users.household_users(db, hid):
        members[u.user_id.lower()] = u
        members[u.full_name.lower()] = u
    created, skipped, errors = 0, 0, []
    rows = list(reader)
    if len(rows) > 5000:
        raise ValidationFailed("At most 5000 rows can be imported at once.")
    for i, row in enumerate(rows, start=2):
        get_ = lambda k, row=row: (row.get(fields[k]) or "").strip() if k in fields else ""  # noqa: E731
        try:
            cat = cats.get(get_("category").lower())
            if cat is None:
                raise ValueError(f"Unknown category '{get_('category')}'")
            try:
                amount = Decimal(get_("amount").replace(",", "").replace("₹", ""))
            except InvalidOperation:
                raise ValueError(f"Invalid amount '{get_('amount')}'")
            if amount <= 0 or amount > MAX_AMOUNT:
                raise ValueError("Amount must be greater than zero")
            pm = (get_("payment_method") or "CASH").upper().replace(" ", "_")
            if pm not in PaymentMethod.__members__:
                raise ValueError(f"Unknown payment method '{pm}'")
            sub = subs.get((cat.id, get_("subcategory").lower())) if get_("subcategory") else None
            payer = members.get(get_("paid_by").lower()) if get_("paid_by") else None
            data = ExpenseCreate(description=get_("description") or cat.name, amount=amount.quantize(Decimal("0.01")),
                                 expense_date=_parse_date(get_("date")), category_id=cat.id,
                                 subcategory_id=sub.id if sub else None, payment_method=pm,
                                 paid_by_id=payer.id if payer else None, notes=get_("notes") or None,
                                 tags=[t for t in get_("tags").split(";") if t.strip()] or None,
                                 allow_duplicate=not skip_duplicates)
            if skip_duplicates and await find_duplicates(db, hid, data.amount, data.expense_date, data.category_id):
                skipped += 1
                continue
            await create(db, ctx, data, ip=ip, notify=False, commit=False)
            created += 1
        except (ValueError, ValidationFailed) as exc:
            errors.append({"row": i, "message": getattr(exc, "message", None) or str(exc)})
    if created:
        for admin in await _admin_recipients(db, hid, ctx.user.id):
            await notification_service.notify(db, admin.id, "expense.imported",
                                              f"{ctx.user.full_name} imported {created} expenses", "",
                                              household_id=hid, link="/expenses.html")
    audit_service.log(db, "expense.bulk_import", actor=ctx.user, household_id=hid,
                      details={"created": created, "skipped": skipped, "errors": len(errors)}, ip=ip)
    await db.commit()
    return {"created": created, "skipped_duplicates": skipped, "errors": errors[:200]}


async def payers(db: AsyncSession, household_id: int) -> list[User]:
    return [u for u in await users.household_users(db, household_id) if u.status in (UserStatus.ACTIVE, UserStatus.DISABLED)]

