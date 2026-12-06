from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound, ValidationFailed
from app.models import Category, Expense, Subcategory
from app.models.enums import DEFAULT_CATEGORIES

PALETTE = ["#2563eb", "#16a34a", "#f59e0b", "#0ea5e9", "#8b5cf6", "#dc2626", "#64748b", "#db2777", "#0d9488",
           "#ea580c", "#7c3aed", "#ca8a04", "#4f46e5", "#059669", "#be123c", "#0891b2", "#a16207", "#9333ea",
           "#475569"]


async def seed_defaults(db: AsyncSession, household_id: int) -> None:
    existing = set(await db.scalars(select(Category.name).where(Category.household_id == household_id)))
    for i, (name, icon) in enumerate(DEFAULT_CATEGORIES):
        if name not in existing:
            db.add(Category(household_id=household_id, name=name, icon=icon, color=PALETTE[i % len(PALETTE)],
                            sort_order=i))
    await db.flush()


async def list_categories(db: AsyncSession, household_id: int, include_inactive: bool = False) -> list[Category]:
    stmt = select(Category).where(Category.household_id == household_id)
    if not include_inactive:
        stmt = stmt.where(Category.is_active.is_(True))
    return list(await db.scalars(stmt.order_by(Category.sort_order, Category.name)))


async def get(db: AsyncSession, household_id: int, category_id: int) -> Category:
    cat = await db.get(Category, category_id)
    if cat is None or cat.household_id != household_id:
        raise NotFound("Category not found.")
    return cat


async def validate_for_expense(db: AsyncSession, household_id: int, category_id: int,
                               subcategory_id: int | None) -> tuple[Category, Subcategory | None]:
    cat = await db.get(Category, category_id)
    if cat is None or cat.household_id != household_id:
        raise ValidationFailed("Please choose a valid category.", details=[{"field": "category_id"}])
    if not cat.is_active:
        raise ValidationFailed(f"The category '{cat.name}' is no longer active.")
    sub = None
    if subcategory_id is not None:
        sub = await db.get(Subcategory, subcategory_id)
        if sub is None or sub.category_id != cat.id:
            raise ValidationFailed("The subcategory does not belong to the selected category.")
    return cat, sub


async def _name_taken(db: AsyncSession, household_id: int, name: str, exclude_id: int | None = None) -> bool:
    stmt = select(Category.id).where(Category.household_id == household_id,
                                     func.lower(Category.name) == name.strip().lower())
    if exclude_id:
        stmt = stmt.where(Category.id != exclude_id)
    return (await db.scalar(stmt)) is not None


async def create(db: AsyncSession, household_id: int, name: str, icon: str = "", color: str = "") -> Category:
    if await _name_taken(db, household_id, name):
        raise Conflict("A category with this name already exists.")
    count = await db.scalar(select(func.count(Category.id)).where(Category.household_id == household_id)) or 0
    cat = Category(household_id=household_id, name=name.strip(), icon=icon, color=color or PALETTE[count % len(PALETTE)],
                   sort_order=count)
    db.add(cat)
    await db.flush()
    await db.refresh(cat, ["subcategories"])
    return cat


async def update(db: AsyncSession, cat: Category, **fields) -> Category:
    if "name" in fields and fields["name"] is not None:
        if await _name_taken(db, cat.household_id, fields["name"], exclude_id=cat.id):
            raise Conflict("A category with this name already exists.")
        cat.name = fields["name"].strip()
    for key in ("icon", "color", "is_active", "sort_order"):
        if fields.get(key) is not None:
            setattr(cat, key, fields[key])
    await db.flush()
    return cat


async def add_subcategory(db: AsyncSession, cat: Category, name: str) -> Subcategory:
    exists = await db.scalar(select(Subcategory.id).where(Subcategory.category_id == cat.id,
                                                          func.lower(Subcategory.name) == name.strip().lower()))
    if exists:
        raise Conflict("This subcategory already exists.")
    sub = Subcategory(category_id=cat.id, name=name.strip())
    db.add(sub)
    await db.flush()
    await db.refresh(cat, ["subcategories"])
    return sub


async def usage_count(db: AsyncSession, category_id: int) -> int:
    return await db.scalar(select(func.count(Expense.id)).where(Expense.category_id == category_id,
                                                                Expense.deleted_at.is_(None))) or 0
