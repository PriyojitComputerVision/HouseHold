"""Synchronises expenses from the database (source of truth) to Google Sheets.

Worksheets maintained in the household spreadsheet:
* "All Expenses"   – every expense from every month in one sheet, sorted by date,
                     with an automatic SUM total (optional, on by default).
* "December 2026"… – one worksheet per month (optional, on by default).
* "Dashboard", "Categories", "Annual Summary" – summaries refreshed after each sync.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound, ValidationFailed
from app.core.timeutils import month_label, now_local, today, utcnow
from app.integrations.google_sheets.client import (
    SheetsClient,
    SheetsError,
    a1,
    make_client,
    service_account_email,
)
from app.integrations.google_sheets.queue import enqueue, get_config
from app.models import Category, Expense, GoogleSheetsConfig, SheetsExpenseMap, SheetsSyncJob
from app.models.enums import JobStatus, SyncOp
from app.services import audit_service, expense_service
from app.services.rbac_service import AuthContext

log = logging.getLogger("app.sheets")

ALL_SHEET = "All Expenses"
HEADER = ["Expense ID", "Date", "Description", "Category", "Subcategory", "Paid By", "Payment Method", "Amount",
          "Created By"]
TOTAL_LABEL_CELL = "K1"
TOTAL_VALUE_CELL = "L1"


def row_for(e: Expense) -> list:
    return [expense_service.expense_code(e), e.expense_date.isoformat(), e.description,
            e.category.name if e.category else "", e.subcategory.name if e.subcategory else "",
            e.paid_by.full_name if e.paid_by else "", ("UPI" if e.payment_method == "UPI" else e.payment_method.replace("_", " ").title()),
            float(e.amount), e.created_by.full_name if e.created_by else ""]


class SheetWriter:
    def __init__(self, client: SheetsClient):
        self.client = client
        self._ids: dict[str, int] | None = None

    async def ids(self) -> dict[str, int]:
        if self._ids is None:
            self._ids = await self.client.sheet_ids()
        return self._ids

    async def ensure(self, title: str, header: list | None = HEADER) -> int:
        ids = await self.ids()
        if title not in ids:
            ids[title] = await self.client.add_sheet(title)
            if header:
                await self.client.update_values(a1(title, "A1"), [header])
                await self._total_formula(title)
        return ids[title]

    async def _total_formula(self, title: str) -> None:
        # Auto-sum of the Amount column, kept beside the table.
        await self.client.update_values(a1(title, f"{TOTAL_LABEL_CELL}:{TOTAL_VALUE_CELL}"),
                                        [["Total (auto-sum)", "=SUM(H2:H)"]])

    async def find_row(self, title: str, code: str) -> int | None:
        col = await self.client.get_values(a1(title, "A1:A"))
        for i, row in enumerate(col, start=1):
            if row and row[0] == code:
                return i
        return None

    async def upsert(self, title: str, e: Expense) -> None:
        sheet_id = await self.ensure(title)
        code = expense_service.expense_code(e)
        idx = await self.find_row(title, code)
        if idx:
            await self.client.update_values(a1(title, f"A{idx}:I{idx}"), [row_for(e)])
        else:
            await self.client.append_values(a1(title, "A:I"), [row_for(e)])
        await self.sort(sheet_id)

    async def remove(self, title: str, code: str) -> None:
        ids = await self.ids()
        if title not in ids:
            return
        idx = await self.find_row(title, code)
        if idx and idx > 1:
            await self.client.batch_update([{"deleteDimension": {"range": {
                "sheetId": ids[title], "dimension": "ROWS", "startIndex": idx - 1, "endIndex": idx}}}])

    async def sort(self, sheet_id: int) -> None:
        await self.client.batch_update([{"sortRange": {
            "range": {"sheetId": sheet_id, "startRowIndex": 1, "startColumnIndex": 0, "endColumnIndex": 9},
            "sortSpecs": [{"dimensionIndex": 1, "sortOrder": "ASCENDING"}, {"dimensionIndex": 0, "sortOrder": "ASCENDING"}],
        }}])

    async def rewrite(self, title: str, header: list, rows: list[list], *, total: bool = True) -> None:
        await self.ensure(title, header=None)
        await self.client.clear(a1(title, "A:Z"))
        await self.client.update_values(a1(title, "A1"), [header, *rows])
        if total:
            await self._total_formula(title)


async def _load_expense(db: AsyncSession, expense_id: int) -> Expense | None:
    return await db.get(Expense, expense_id)


async def _sync_upsert(db: AsyncSession, w: SheetWriter, cfg: GoogleSheetsConfig, expense_id: int) -> None:
    e = await _load_expense(db, expense_id)
    if e is None or e.deleted_at is not None:
        await _sync_delete(db, w, cfg, expense_id)
        return
    code = expense_service.expense_code(e)
    mapping = await db.get(SheetsExpenseMap, e.id)
    month_title = month_label(e.expense_date.year, e.expense_date.month)
    if cfg.monthly_sheets:
        if mapping and mapping.sheet_title != month_title:
            await w.remove(mapping.sheet_title, code)  # the expense moved to a different month
        await w.upsert(month_title, e)
    if cfg.all_in_one_sheet:
        await w.upsert(ALL_SHEET, e)
    if mapping is None:
        db.add(SheetsExpenseMap(expense_id=e.id, household_id=e.household_id, sheet_title=month_title,
                                synced_at=utcnow()))
    else:
        mapping.sheet_title = month_title
        mapping.synced_at = utcnow()


async def _sync_delete(db: AsyncSession, w: SheetWriter, cfg: GoogleSheetsConfig, expense_id: int) -> None:
    code = f"EXP-{expense_id:06d}"
    mapping = await db.get(SheetsExpenseMap, expense_id)
    if mapping:
        await w.remove(mapping.sheet_title, code)
        await db.delete(mapping)
    await w.remove(ALL_SHEET, code)


async def _household_expenses(db: AsyncSession, household_id: int) -> list[Expense]:
    return list((await db.scalars(select(Expense).where(Expense.household_id == household_id,
                                                         Expense.deleted_at.is_(None))
                                  .order_by(Expense.expense_date, Expense.id))).unique())


async def full_resync(db: AsyncSession, w: SheetWriter, cfg: GoogleSheetsConfig) -> int:
    """Dump everything: rewrite the All Expenses sheet and every monthly sheet from the database."""
    expenses = await _household_expenses(db, cfg.household_id)
    if cfg.all_in_one_sheet:
        await w.rewrite(ALL_SHEET, HEADER, [row_for(e) for e in expenses])
    if cfg.monthly_sheets:
        by_month: dict[tuple[int, int], list[Expense]] = defaultdict(list)
        for e in expenses:
            by_month[(e.expense_date.year, e.expense_date.month)].append(e)
        for (y, m), items in sorted(by_month.items()):
            await w.rewrite(month_label(y, m), HEADER, [row_for(e) for e in items])
    existing = {m.expense_id: m for m in await db.scalars(
        select(SheetsExpenseMap).where(SheetsExpenseMap.household_id == cfg.household_id))}
    for e in expenses:
        title = month_label(e.expense_date.year, e.expense_date.month)
        if e.id in existing:
            existing.pop(e.id).sheet_title = title
        else:
            db.add(SheetsExpenseMap(expense_id=e.id, household_id=e.household_id, sheet_title=title, synced_at=utcnow()))
    for stale in existing.values():
        await db.delete(stale)
    return len(expenses)


async def refresh_summaries(db: AsyncSession, w: SheetWriter, household_id: int) -> None:
    expenses = await _household_expenses(db, household_id)
    cats = {c.id: c.name for c in await db.scalars(select(Category).where(Category.household_id == household_id))}
    t = today()
    by_year_month: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
    by_cat_month: dict[tuple[int, int], Decimal] = defaultdict(Decimal)
    for e in expenses:
        by_year_month[(e.expense_date.year, e.expense_date.month)] += e.amount
        if e.expense_date.year == t.year:
            by_cat_month[(e.category_id, e.expense_date.month)] += e.amount
    month_total = by_year_month.get((t.year, t.month), Decimal(0))
    year_total = sum((v for (y, _), v in by_year_month.items() if y == t.year), Decimal(0))
    dashboard = [
        ["Household Expense Dashboard", ""],
        ["Last updated (IST)", now_local().strftime("%d %b %Y %H:%M")],
        [f"Total for {month_label(t.year, t.month)}", float(month_total)],
        [f"Total for {t.year}", float(year_total)],
        ["Total transactions (all time)", len(expenses)],
        ["Total spent (all time)", float(sum((e.amount for e in expenses), Decimal(0)))],
    ]
    await w.rewrite("Dashboard", dashboard[0], dashboard[1:], total=False)
    months = list(range(1, 13))
    cat_rows = []
    for cid, name in sorted(cats.items(), key=lambda kv: kv[1]):
        vals = [float(by_cat_month.get((cid, m), 0)) for m in months]
        if any(vals):
            cat_rows.append([name, *vals, sum(vals)])
    await w.rewrite("Categories", [f"Category ({t.year})", *[month_label(t.year, m)[:3] for m in months], "Total"],
                    cat_rows, total=False)
    years = sorted({y for y, _ in by_year_month})
    annual = [[y, *[float(by_year_month.get((y, m), 0)) for m in months],
               float(sum((by_year_month.get((y, m), Decimal(0)) for m in months), Decimal(0)))] for y in years]
    await w.rewrite("Annual Summary", ["Year", *[month_label(2000, m)[:3] for m in months], "Total"], annual, total=False)


async def process_job(db: AsyncSession, job: SheetsSyncJob, client: SheetsClient | None = None) -> None:
    cfg = await get_config(db, job.household_id)
    if cfg is None or not cfg.enabled or not cfg.spreadsheet_id:
        job.status = JobStatus.CANCELLED
        job.last_error = "Google Sheets sync is disabled"
        job.finished_at = utcnow()
        await db.commit()
        return
    w = SheetWriter(client or make_client(cfg.spreadsheet_id))
    job.attempts += 1
    job.started_at = utcnow()
    try:
        if job.operation == SyncOp.FULL_RESYNC:
            await full_resync(db, w, cfg)
        elif job.operation == SyncOp.UPSERT and job.expense_id:
            await _sync_upsert(db, w, cfg, job.expense_id)
        elif job.operation == SyncOp.DELETE and job.expense_id:
            await _sync_delete(db, w, cfg, job.expense_id)
        await refresh_summaries(db, w, job.household_id)
        job.status = JobStatus.SUCCEEDED
        job.finished_at = utcnow()
        job.last_error = None
        cfg.last_success_at = utcnow()
        cfg.last_error = None
    except SheetsError as exc:
        _fail(job, cfg, str(exc), exc.retryable)
    except Exception as exc:  # never let a sync problem crash the worker
        log.exception("Unexpected Google Sheets sync error for job %s", job.id)
        _fail(job, cfg, f"Unexpected error: {exc}", True)
    await db.commit()


def _fail(job: SheetsSyncJob, cfg: GoogleSheetsConfig, message: str, retryable: bool) -> None:
    job.last_error = message[:1000]
    cfg.last_error = message[:1000]
    cfg.last_error_at = utcnow()
    if retryable and job.attempts < job.max_attempts:
        job.status = JobStatus.QUEUED
        job.next_attempt_at = utcnow() + timedelta(minutes=2 ** job.attempts)  # exponential backoff
        log.warning("Sheets sync job %s failed (attempt %s), will retry: %s", job.id, job.attempts, message)
    else:
        job.status = JobStatus.FAILED
        job.finished_at = utcnow()
        log.error("Sheets sync job %s failed permanently: %s", job.id, message)


# ------------------------------------------------------------------ admin operations
async def configure(db: AsyncSession, ctx: AuthContext, *, enabled: bool, spreadsheet_id: str | None, auto_sync: bool,
                    all_in_one_sheet: bool, monthly_sheets: bool, ip: str = "") -> GoogleSheetsConfig:
    cfg = await get_config(db, ctx.household_id)
    if spreadsheet_id:
        spreadsheet_id = spreadsheet_id.strip()
        if "/d/" in spreadsheet_id:  # accept a full spreadsheet URL
            spreadsheet_id = spreadsheet_id.split("/d/")[1].split("/")[0]
        if not all(c.isalnum() or c in "-_" for c in spreadsheet_id) or len(spreadsheet_id) > 120:
            raise ValidationFailed("That does not look like a valid Google Sheets ID or URL.")
    if enabled and not spreadsheet_id:
        raise ValidationFailed("Enter the spreadsheet ID (or URL) to enable synchronisation.")
    if not all_in_one_sheet and not monthly_sheets:
        raise ValidationFailed("Choose at least one: the All Expenses sheet or monthly sheets.")
    if cfg is None:
        cfg = GoogleSheetsConfig(household_id=ctx.household_id)
        db.add(cfg)
    cfg.enabled, cfg.spreadsheet_id, cfg.auto_sync = enabled, spreadsheet_id or None, auto_sync
    cfg.all_in_one_sheet, cfg.monthly_sheets = all_in_one_sheet, monthly_sheets
    cfg.updated_by_id = ctx.user.id
    audit_service.log(db, "sheets.configure", actor=ctx.user, ip=ip,
                      details={"enabled": enabled, "auto_sync": auto_sync, "all_in_one": all_in_one_sheet,
                               "monthly": monthly_sheets})
    await db.commit()
    return cfg


async def test_connection(db: AsyncSession, ctx: AuthContext) -> dict:
    cfg = await get_config(db, ctx.household_id)
    if cfg is None or not cfg.spreadsheet_id:
        raise NotFound("Google Sheets is not configured.")
    try:
        title = await make_client(cfg.spreadsheet_id).title()
    except SheetsError as exc:
        log.warning("Google Sheets connection test failed: %s", exc)
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "spreadsheet_title": title}


async def request_sync(db: AsyncSession, ctx: AuthContext, ip: str = "") -> SheetsSyncJob:
    """'Sync Now' / 'Dump everything': queue a full rewrite of all sheets."""
    job = await enqueue(db, ctx.household_id, SyncOp.FULL_RESYNC, requested_by_id=ctx.user.id, force=True)
    if job is None:
        raise ValidationFailed("Enable Google Sheets sync and enter a spreadsheet ID first.")
    audit_service.log(db, "sheets.sync_requested", actor=ctx.user, ip=ip)
    await db.commit()
    return job


async def status(db: AsyncSession, household_id: int) -> dict:
    cfg = await get_config(db, household_id)
    jobs = list(await db.scalars(select(SheetsSyncJob).where(SheetsSyncJob.household_id == household_id)
                                 .order_by(SheetsSyncJob.id.desc()).limit(20)))
    counts: dict[str, int] = defaultdict(int)
    for j in await db.scalars(select(SheetsSyncJob.status).where(SheetsSyncJob.household_id == household_id)):
        counts[j] += 1
    from app.core.config import get_settings

    return {
        "configured": cfg is not None and bool(cfg.spreadsheet_id),
        "enabled": bool(cfg and cfg.enabled), "auto_sync": bool(cfg.auto_sync) if cfg else True,
        "all_in_one_sheet": bool(cfg.all_in_one_sheet) if cfg else True,
        "monthly_sheets": bool(cfg.monthly_sheets) if cfg else True,
        "spreadsheet_id": cfg.spreadsheet_id if cfg else None,
        "spreadsheet_url": f"https://docs.google.com/spreadsheets/d/{cfg.spreadsheet_id}" if cfg and cfg.spreadsheet_id else None,
        "last_success_at": cfg.last_success_at if cfg else None, "last_error": cfg.last_error if cfg else None,
        "last_error_at": cfg.last_error_at if cfg else None,
        "service_account_email": service_account_email(),
        "credentials_configured": bool(get_settings().google_service_account_file
                                       and get_settings().google_service_account_file.exists()),
        "queue": dict(counts),
        "recent_jobs": [{"id": j.id, "operation": j.operation, "status": j.status, "attempts": j.attempts,
                         "expense_id": j.expense_id, "last_error": j.last_error, "created_at": j.created_at,
                         "finished_at": j.finished_at} for j in jobs],
    }


async def retry_failed(db: AsyncSession, ctx: AuthContext) -> int:
    jobs = list(await db.scalars(select(SheetsSyncJob).where(SheetsSyncJob.household_id == ctx.household_id,
                                                             SheetsSyncJob.status == JobStatus.FAILED)))
    for j in jobs:
        j.status = JobStatus.QUEUED
        j.attempts = 0
        j.next_attempt_at = utcnow()
    await db.commit()
    return len(jobs)
