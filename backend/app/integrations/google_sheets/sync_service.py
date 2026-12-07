"""Synchronises expenses from the database (source of truth) to Google Sheets.

Worksheets maintained in the household spreadsheet:
* "All Expenses"   – every expense from every month in one sheet, sorted by date,
                     with an automatic SUM total (optional, on by default).
* "December 2026"… – one worksheet per month (optional, on by default).
* "Dashboard", "Categories", "Annual Summary" – summaries refreshed after each sync.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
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


def row_for(e: Expense) -> list:
    return [expense_service.expense_code(e), e.expense_date.isoformat(), e.description,
            e.category.name if e.category else "", e.subcategory.name if e.subcategory else "",
            e.paid_by.full_name if e.paid_by else "", ("UPI" if e.payment_method == "UPI" else e.payment_method.replace("_", " ").title()),
            float(e.amount), e.created_by.full_name if e.created_by else ""]


MONTH_TITLE = re.compile(r"^(January|February|March|April|May|June|July|August|September|October|November|"
                         r"December) \d{4}$")
SUMMARY_SHEETS = ("Dashboard", "Categories", "Annual Summary")


def _with_total(header: list) -> list:
    """Header row with the auto-sum of the Amount column beside the table (K1:L1)."""
    return [*header, "", "Total (auto-sum)", "=SUM(H2:H)"]


def _row_hash(title: str, row: list) -> str:
    """Checkpoint of one row. The Dashboard's "last updated" time is ignored, so it alone never causes a write."""
    if title == "Dashboard" and row and row[0] == "Last updated (IST)":
        row = [row[0]]
    return hashlib.sha256(json.dumps(row, default=str, ensure_ascii=False).encode()).hexdigest()[:16]


def _blocks(indices: list[int]) -> list[tuple[int, int]]:
    """Consecutive row indices grouped into (first, last) blocks."""
    out: list[tuple[int, int]] = []
    for i in indices:
        if out and i == out[-1][1] + 1:
            out[-1] = (out[-1][0], i)
        else:
            out.append((i, i))
    return out


class SheetWriter:
    """Writes only the data that changed since the last checkpoint: changed rows of changed sheets, in a
    few batched requests (at most 3 writes per sync, whatever its size), far below Google's quota.
    Checkpoints are saved only after a successful write, so anything that failed is written again."""

    def __init__(self, client: SheetsClient):
        self.client = client
        self.written: dict[str, int] = {}  # sheet title -> rows written (for logs and tests)

    async def write_changed(self, sheets: dict[str, list[list]], checkpoints: dict, *,
                            force: bool = False) -> dict[str, list[str]]:
        existing = await self.client.sheet_ids()                       # 1 read
        new_cp: dict[str, list[str]] = {}
        clears: list[str] = []
        data: list[tuple[str, list[list]]] = []
        missing = [t for t in sheets if t not in existing]
        for title, rows in sheets.items():
            hashes = [_row_hash(title, r) for r in rows]
            new_cp[title] = hashes
            old = checkpoints.get(title)
            width = max((len(r) for r in rows), default=1)
            padded = [list(r) + [""] * (width - len(r)) for r in rows]  # "" also clears leftover cells
            if force or title in missing or not isinstance(old, list):
                clears.append(a1(title, "A:Z"))
                if rows:
                    data.append((a1(title, "A1"), padded))
                self.written[title] = len(rows)
                continue
            changed = [i for i, h in enumerate(hashes) if i >= len(old) or old[i] != h]
            if title == "Dashboard" and changed and len(rows) > 1:
                changed = sorted(set(changed) | {1})  # refresh "last updated" whenever the dashboard changes
            for first, last in _blocks(changed):
                data.append((a1(title, f"A{first + 1}"), padded[first:last + 1]))
            if len(old) > len(rows):
                clears.append(a1(title, f"A{len(rows) + 1}:Z{len(old)}"))  # rows that disappeared
            if changed or len(old) > len(rows):
                self.written[title] = len(changed)
        # Month tabs we wrote before that no longer have expenses are emptied.
        for title in existing:
            if title not in sheets and MONTH_TITLE.match(title) and (force or title in checkpoints):
                clears.append(a1(title, "A:Z"))
                self.written[title] = 0
        if missing:
            await self.client.add_sheets(missing)                      # 1 write
        if clears:
            await self.client.values_batch_clear(clears)               # 1 write
        if data:
            await self.client.values_batch_update(data)                # 1 write
        return new_cp


async def _household_expenses(db: AsyncSession, household_id: int) -> list[Expense]:
    return list((await db.scalars(select(Expense).where(Expense.household_id == household_id,
                                                         Expense.deleted_at.is_(None))
                                  .order_by(Expense.expense_date, Expense.id))).unique())


def _summaries(expenses: list[Expense], cats: dict[int, str]) -> dict[str, list[list]]:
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
    months = list(range(1, 13))
    cat_rows = []
    for cid, name in sorted(cats.items(), key=lambda kv: kv[1]):
        vals = [float(by_cat_month.get((cid, m), 0)) for m in months]
        if any(vals):
            cat_rows.append([name, *vals, sum(vals)])
    years = sorted({y for y, _ in by_year_month})
    annual = [[y, *[float(by_year_month.get((y, m), 0)) for m in months],
               float(sum((by_year_month.get((y, m), Decimal(0)) for m in months), Decimal(0)))] for y in years]
    return {
        "Dashboard": dashboard,
        "Categories": [[f"Category ({t.year})", *[month_label(t.year, m)[:3] for m in months], "Total"], *cat_rows],
        "Annual Summary": [["Year", *[month_label(2000, m)[:3] for m in months], "Total"], *annual],
    }


async def sync_household(db: AsyncSession, w: SheetWriter, cfg: GoogleSheetsConfig, *, force: bool = False) -> int:
    """Bring the spreadsheet in line with the database (source of truth) in one batched pass, writing only
    the sheets that changed since the last checkpoint (``force`` rewrites them all)."""
    expenses = await _household_expenses(db, cfg.household_id)
    cats = {c.id: c.name for c in await db.scalars(select(Category).where(Category.household_id == cfg.household_id))}
    sheets: dict[str, list[list]] = {}
    if cfg.all_in_one_sheet:
        sheets[ALL_SHEET] = [_with_total(HEADER), *[row_for(e) for e in expenses]]
    if cfg.monthly_sheets:
        by_month: dict[tuple[int, int], list[Expense]] = defaultdict(list)
        for e in expenses:
            by_month[(e.expense_date.year, e.expense_date.month)].append(e)
        for (y, m), items in sorted(by_month.items()):
            sheets[month_label(y, m)] = [_with_total(HEADER), *[row_for(e) for e in items]]
    sheets.update(_summaries(expenses, cats))
    cfg.sheet_checkpoints = await w.write_changed(sheets, cfg.sheet_checkpoints or {}, force=force)
    if w.written:
        log.info("Google Sheets: wrote %s", ", ".join(f"{t} ({n} rows)" for t, n in list(w.written.items())[:8]))
    existing = {m.expense_id: m for m in await db.scalars(
        select(SheetsExpenseMap).where(SheetsExpenseMap.household_id == cfg.household_id))}
    for e in expenses:
        title = month_label(e.expense_date.year, e.expense_date.month)
        if e.id in existing:
            mapping = existing.pop(e.id)
            mapping.sheet_title, mapping.synced_at = title, utcnow()
        else:
            db.add(SheetsExpenseMap(expense_id=e.id, household_id=e.household_id, sheet_title=title, synced_at=utcnow()))
    for stale in existing.values():
        await db.delete(stale)
    return len(expenses)


async def process_household(db: AsyncSession, household_id: int, jobs: list[SheetsSyncJob],
                            client: SheetsClient | None = None) -> None:
    """All queued changes of a household are handled by one batched sync."""
    cfg = await get_config(db, household_id)
    if cfg is None or not cfg.enabled or not cfg.spreadsheet_id:
        for job in jobs:
            job.status = JobStatus.CANCELLED
            job.last_error = "Google Sheets sync is disabled"
            job.finished_at = utcnow()
        await db.commit()
        return
    w = SheetWriter(client or make_client(cfg.spreadsheet_id))
    for job in jobs:
        job.attempts += 1
        job.started_at = utcnow()
    # "Sync now" (asked for by a person) rewrites every sheet, to repair hand edits; automatic and
    # nightly syncs only write what changed.
    force = any(j.operation == SyncOp.FULL_RESYNC and j.requested_by_id for j in jobs)
    try:
        await sync_household(db, w, cfg, force=force)
        for job in jobs:
            job.status = JobStatus.SUCCEEDED
            job.finished_at = utcnow()
            job.last_error = None
        cfg.last_success_at = utcnow()
        cfg.last_error = None
        covered = await db.scalars(select(SheetsSyncJob).where(SheetsSyncJob.household_id == household_id,
                                                               SheetsSyncJob.status == JobStatus.FAILED))
        for old in covered:
            old.status = JobStatus.SUCCEEDED
            old.finished_at = utcnow()
            old.last_error = "Rewritten by a later successful sync"
    except SheetsError as exc:
        for job in jobs:
            _fail(job, cfg, str(exc), exc.retryable)
    except Exception as exc:  # never let a sync problem crash the worker
        log.exception("Unexpected Google Sheets sync error for household %s", household_id)
        for job in jobs:
            _fail(job, cfg, f"Unexpected error: {exc}", True)
    await db.commit()


async def process_job(db: AsyncSession, job: SheetsSyncJob, client: SheetsClient | None = None) -> None:
    await process_household(db, job.household_id, [job], client)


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
    if cfg.spreadsheet_id != (spreadsheet_id or None):
        cfg.sheet_checkpoints = None  # a different spreadsheet: write everything the first time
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
