from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer

from app.core.timeutils import to_local

# Money is serialised as a string ("1234.50") so no precision is lost in JSON.
MoneyOut = Annotated[Decimal, PlainSerializer(lambda v: f"{v:.2f}" if v is not None else None, return_type=str)]
# Timestamps are returned in IST with offset, e.g. 2026-12-06T09:30:00+05:30
LocalDT = Annotated[datetime, PlainSerializer(lambda v: to_local(v).isoformat() if v else None, return_type=str)]


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int
    pages: int


class Message(BaseModel):
    message: str


class IdList(BaseModel):
    ids: list[int] = Field(default_factory=list, max_length=500)
