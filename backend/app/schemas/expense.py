from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.models.enums import PaymentMethod
from app.schemas.common import ORM, LocalDT, MoneyOut

MAX_AMOUNT = Decimal("100000000")  # ₹10 crore per entry


def _clean_tags(v: list[str] | None) -> list[str] | None:
    if v is None:
        return None
    out = []
    for t in v:
        t = " ".join(str(t).split())[:30]
        if t and t.lower() not in [x.lower() for x in out]:
            out.append(t)
    return out[:10]


class ExpenseBase(BaseModel):
    description: str = Field(min_length=1, max_length=200)
    amount: Decimal = Field(gt=0, le=MAX_AMOUNT, decimal_places=2)
    currency: str = Field(default="INR", min_length=3, max_length=3)
    expense_date: date
    category_id: int
    subcategory_id: int | None = None
    payment_method: PaymentMethod = PaymentMethod.CASH
    paid_by_id: int | None = None
    notes: str | None = Field(default=None, max_length=1000)
    tags: list[str] | None = None

    @field_validator("description")
    @classmethod
    def _desc(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v:
            raise ValueError("Description is required")
        return v

    @field_validator("currency")
    @classmethod
    def _cur(cls, v: str) -> str:
        if not v.isalpha():
            raise ValueError("Currency must be a 3-letter code")
        return v.upper()

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str] | None) -> list[str] | None:
        return _clean_tags(v)


class ExpenseCreate(ExpenseBase):
    allow_duplicate: bool = False


class ExpenseUpdate(BaseModel):
    description: str | None = Field(default=None, min_length=1, max_length=200)
    amount: Decimal | None = Field(default=None, gt=0, le=MAX_AMOUNT, decimal_places=2)
    expense_date: date | None = None
    category_id: int | None = None
    subcategory_id: int | None = None
    payment_method: PaymentMethod | None = None
    paid_by_id: int | None = None
    notes: str | None = Field(default=None, max_length=1000)
    tags: list[str] | None = None
    clear_subcategory: bool = False

    @field_validator("tags")
    @classmethod
    def _tags(cls, v: list[str] | None) -> list[str] | None:
        return _clean_tags(v)


class ReceiptOut(ORM):
    id: int
    original_filename: str
    content_type: str
    size_bytes: int
    uploaded_at: LocalDT


class ExpenseOut(ORM):
    id: int
    code: str
    description: str
    amount: MoneyOut
    currency: str
    expense_date: date
    category_id: int
    category_name: str
    category_icon: str
    category_color: str
    subcategory_id: int | None
    subcategory_name: str | None
    payment_method: str
    paid_by_id: int | None
    paid_by_name: str | None
    created_by_id: int | None
    created_by_name: str | None
    notes: str | None
    tags: list[str] | None
    is_recurring: bool
    recurring_expense_id: int | None
    receipts: list[ReceiptOut]
    created_at: LocalDT
    updated_at: LocalDT
    can_edit: bool = False


class ExpenseQuery(BaseModel):
    year: int | None = Field(default=None, ge=2000, le=2100)
    month: int | None = Field(default=None, ge=1, le=12)
    date_from: date | None = None
    date_to: date | None = None
    category_id: list[int] | None = None
    paid_by_id: list[int] | None = None
    payment_method: list[PaymentMethod] | None = None
    search: str | None = Field(default=None, max_length=100)
    min_amount: Decimal | None = None
    max_amount: Decimal | None = None
    # Only known columns (mapped to SQL by expense_service.SORT_FIELDS); never passed to SQL as text.
    sort: str = Field(default="-expense_date",
                      pattern=r"^-?(expense_date|amount|description|created_at|category|payment_method)$")
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=50, ge=1, le=500)
    # Rows come back ordered by group first, with per-group totals over every matching row (not just the page).
    group_by: Literal["date", "week", "month", "year", "contributor"] | None = None


class BulkImportResult(BaseModel):
    created: int
    skipped_duplicates: int
    errors: list[dict]
