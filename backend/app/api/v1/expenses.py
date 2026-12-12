"""Expenses, receipts and categories. RBAC+ABAC via guard(); record-level ABAC in services."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, File, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from pydantic import ValidationError as SchemaError

from app.api.deps import DB, client_ip
from app.api.guards import ADMIN_UP, guard
from app.api.v1.serializers import jsonable
from app.core.errors import ValidationFailed
from app.models.enums import Perm
from app.schemas.expense import ExpenseCreate, ExpenseQuery, ExpenseUpdate
from app.services import category_service, expense_service, receipt_service
from app.services.rbac_service import AuthContext

router = APIRouter(prefix="/expenses", tags=["expenses"])


def _query(year: int | None, month: int | None, date_from: date | None, date_to: date | None,
           category_id: list[int] | None, paid_by_id: list[int] | None, payment_method: list[str] | None,
           search: str | None, min_amount: Decimal | None, max_amount: Decimal | None, sort: str, page: int,
           page_size: int, group_by: str | None = None) -> ExpenseQuery:
    try:
        return ExpenseQuery(year=year, month=month, date_from=date_from, date_to=date_to, category_id=category_id,
                            paid_by_id=paid_by_id, payment_method=payment_method, search=search,
                            min_amount=min_amount, max_amount=max_amount, sort=sort, page=page, page_size=page_size,
                            group_by=group_by or None)
    except SchemaError as exc:
        fields = sorted({str(e["loc"][0]) for e in exc.errors() if e.get("loc")})
        raise ValidationFailed("Some filters are not valid.", details=[{"field": f} for f in fields]) from None


@router.get("")
async def list_expenses(
    db: DB,
    year: int | None = None, month: int | None = None, date_from: date | None = None, date_to: date | None = None,
    category_id: Annotated[list[int] | None, Query()] = None, paid_by_id: Annotated[list[int] | None, Query()] = None,
    payment_method: Annotated[list[str] | None, Query()] = None, search: str | None = None,
    min_amount: Decimal | None = None, max_amount: Decimal | None = None, sort: str = "-expense_date",
    page: int = 1, page_size: int = 50, group_by: str | None = None,
    ctx: AuthContext = guard("expense", "list"),
):
    q = _query(year, month, date_from, date_to, category_id, paid_by_id, payment_method, search, min_amount,
               max_amount, sort, page, page_size, group_by)
    return jsonable(await expense_service.list_expenses(db, ctx, q))


@router.post("", status_code=201)
async def create_expense(body: ExpenseCreate, request: Request, db: DB, ctx: AuthContext = guard("expense", "create")):
    e = await expense_service.create(db, ctx, body, ip=client_ip(request))
    return jsonable(expense_service.to_out(e, ctx))


@router.post("/import")
async def import_csv(request: Request, db: DB, file: UploadFile = File(...), skip_duplicates: bool = True,
                     ctx: AuthContext = guard("expense", "import")):
    content = await file.read(5 * 1024 * 1024 + 1)
    if len(content) > 5 * 1024 * 1024:
        from app.core.errors import ValidationFailed

        raise ValidationFailed("The CSV file is too large (maximum 5 MB).")
    return await expense_service.bulk_import(db, ctx, content, skip_duplicates=skip_duplicates, ip=client_ip(request))


@router.get("/{expense_id}")
async def get_expense(expense_id: int, db: DB, ctx: AuthContext = guard("expense", "list")):
    return jsonable(expense_service.to_out(await expense_service.get(db, ctx, expense_id, "view"), ctx))


@router.patch("/{expense_id}")
async def update_expense(expense_id: int, body: ExpenseUpdate, request: Request, db: DB,
                         ctx: AuthContext = guard("expense", "list")):
    e = await expense_service.update(db, ctx, expense_id, body, ip=client_ip(request))
    return jsonable(expense_service.to_out(e, ctx))


@router.delete("/{expense_id}")
async def delete_expense(expense_id: int, request: Request, db: DB, ctx: AuthContext = guard("expense", "list")):
    await expense_service.delete(db, ctx, expense_id, ip=client_ip(request))
    return {"message": "Expense deleted."}


class DuplicateIn(BaseModel):
    expense_date: date | None = None


@router.post("/{expense_id}/duplicate", status_code=201)
async def duplicate_expense(expense_id: int, body: DuplicateIn, request: Request, db: DB,
                            ctx: AuthContext = guard("expense", "create")):
    e = await expense_service.duplicate(db, ctx, expense_id, body.expense_date, ip=client_ip(request))
    return jsonable(expense_service.to_out(e, ctx))


@router.post("/{expense_id}/receipts", status_code=201)
async def upload_receipt(expense_id: int, request: Request, db: DB, file: UploadFile = File(...),
                         ctx: AuthContext = guard("expense", "list")):
    from app.core.config import get_settings

    data = await file.read(get_settings().max_receipt_mb * 1024 * 1024 + 1)
    r = await receipt_service.upload(db, ctx, expense_id, file.filename or "receipt", data, ip=client_ip(request))
    return jsonable({"id": r.id, "original_filename": r.original_filename, "content_type": r.content_type,
                     "size_bytes": r.size_bytes, "uploaded_at": r.uploaded_at})


receipts_router = APIRouter(prefix="/receipts", tags=["receipts"])


@receipts_router.get("/{receipt_id}")
async def download_receipt(receipt_id: int, db: DB, download: bool = False,
                           ctx: AuthContext = guard("expense", "list")):
    from urllib.parse import quote

    r, data = await receipt_service.get_for_download(db, ctx, receipt_id)
    disposition = "attachment" if download else "inline"
    return Response(content=data, media_type=r.content_type, headers={
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(r.original_filename)}",
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@receipts_router.delete("/{receipt_id}")
async def delete_receipt(receipt_id: int, request: Request, db: DB, ctx: AuthContext = guard("expense", "list")):
    await receipt_service.delete(db, ctx, receipt_id, ip=client_ip(request))
    return {"message": "Receipt removed."}


# ------------------------------------------------------------------ categories
categories_router = APIRouter(prefix="/categories", tags=["categories"])
CatManage = guard("category", "manage", roles=ADMIN_UP, perm=Perm.CATEGORIES_MANAGE)


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    icon: str = Field(default="", max_length=16)
    color: str = Field(default="", pattern=r"^(#[0-9a-fA-F]{6})?$")


class CategoryPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    icon: str | None = Field(default=None, max_length=16)
    color: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    is_active: bool | None = None
    sort_order: int | None = Field(default=None, ge=0, le=1000)


class SubcategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


def _cat_out(c) -> dict:
    return {"id": c.id, "name": c.name, "icon": c.icon, "color": c.color, "is_active": c.is_active,
            "sort_order": c.sort_order,
            "subcategories": [{"id": s.id, "name": s.name, "is_active": s.is_active} for s in c.subcategories]}


@categories_router.get("")
async def list_categories(db: DB, include_inactive: bool = False, ctx: AuthContext = guard("category", "view")):
    return [_cat_out(c) for c in await category_service.list_categories(db, ctx.household_id, include_inactive)]


@categories_router.post("", status_code=201)
async def create_category(body: CategoryIn, db: DB, ctx: AuthContext = CatManage):
    c = await category_service.create(db, ctx.household_id, body.name, body.icon, body.color)
    from app.services import audit_service

    audit_service.log(db, "category.create", actor=ctx.user, entity_type="category", entity_id=c.id,
                      details={"name": c.name})
    await db.commit()
    return _cat_out(c)


@categories_router.patch("/{category_id}")
async def update_category(category_id: int, body: CategoryPatch, db: DB, ctx: AuthContext = CatManage):
    from app.services import audit_service

    c = await category_service.get(db, ctx.household_id, category_id)
    await category_service.update(db, c, **body.model_dump(exclude_unset=True))
    audit_service.log(db, "category.update", actor=ctx.user, entity_type="category", entity_id=c.id,
                      details=body.model_dump(exclude_unset=True))
    await db.commit()
    await db.refresh(c, ["subcategories"])
    return _cat_out(c)


@categories_router.post("/{category_id}/subcategories", status_code=201)
async def add_subcategory(category_id: int, body: SubcategoryIn, db: DB, ctx: AuthContext = CatManage):
    c = await category_service.get(db, ctx.household_id, category_id)
    await category_service.add_subcategory(db, c, body.name)
    await db.commit()
    await db.refresh(c, ["subcategories"])
    return _cat_out(c)
