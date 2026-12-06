"""Load real household records from the database into pandas structures."""

from __future__ import annotations

import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Budget, Category, Expense, MLSettings


async def history_start(db: AsyncSession, household_id: int):
    """First day that counts for analysis, set by an admin (None = all history)."""
    return await db.scalar(select(MLSettings.history_start).where(MLSettings.household_id == household_id))


async def ignored_months(db: AsyncSession, household_id: int) -> set[tuple[int, int]]:
    """Individual months an admin chose to ignore, as {(year, month)}."""
    raw = await db.scalar(select(MLSettings.ignored_months).where(MLSettings.household_id == household_id))
    return {(int(m[:4]), int(m[5:7])) for m in (raw or [])}


async def transactions(db: AsyncSession, household_id: int) -> pd.DataFrame:
    rows = await db.execute(
        select(Expense.id, Expense.expense_date, Expense.amount, Expense.category_id, Category.name, Expense.description)
        .join(Category, Category.id == Expense.category_id)
        .where(Expense.household_id == household_id, Expense.deleted_at.is_(None),
               *([Expense.expense_date >= start] if (start := await history_start(db, household_id)) else [])))
    skip = await ignored_months(db, household_id)
    data = [{"id": r[0], "expense_date": r[1], "amount": float(r[2]), "category_id": int(r[3]), "category_name": r[4],
             "description": r[5]} for r in rows if (r[1].year, r[1].month) not in skip]
    df = pd.DataFrame(data, columns=["id", "expense_date", "amount", "category_id", "category_name", "description"])
    # Ignored months are left out of the monthly series (not treated as months with no spending).
    df.attrs["ignored_months"] = sorted(pd.Timestamp(year=y, month=m, day=1) for y, m in skip)
    return df


async def categories(db: AsyncSession, household_id: int) -> dict[int, Category]:
    return {c.id: c for c in (await db.scalars(select(Category).where(Category.household_id == household_id))).unique()}


async def budgets(db: AsyncSession, household_id: int, months: list[tuple[int, int]]) -> dict:
    """Effective (carry-forward) budgets: {(category_id|None, year, month): amount}."""
    rows = list((await db.scalars(select(Budget).where(Budget.household_id == household_id)
                                  .order_by(Budget.year, Budget.month))).unique())
    out = {}
    for y, m in months:
        key = y * 12 + m
        current: dict = {}
        for b in rows:
            if b.year * 12 + b.month <= key:
                current[b.category_id] = float(b.amount)
        for cid, amt in current.items():
            if amt > 0:
                out[(cid, y, m)] = amt
    return out
