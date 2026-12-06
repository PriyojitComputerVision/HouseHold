"""Persistent sync-job queue. Expenses are always saved to the database first;
a job is queued in the same transaction and processed later by the worker, so
Google Sheets being unavailable never blocks or loses an expense."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutils import utcnow
from app.models import GoogleSheetsConfig, SheetsSyncJob
from app.models.enums import JobStatus, SyncOp


async def get_config(db: AsyncSession, household_id: int) -> GoogleSheetsConfig | None:
    return await db.scalar(select(GoogleSheetsConfig).where(GoogleSheetsConfig.household_id == household_id))


async def enqueue(db: AsyncSession, household_id: int, op: SyncOp, expense_id: int | None = None, *,
                  requested_by_id: int | None = None, force: bool = False) -> SheetsSyncJob | None:
    cfg = await get_config(db, household_id)
    if cfg is None or not cfg.enabled or not cfg.spreadsheet_id:
        return None
    if not force and not cfg.auto_sync:
        return None
    if expense_id is not None:
        # Collapse repeated queued operations for the same expense into the latest one.
        pending = await db.scalars(select(SheetsSyncJob).where(
            SheetsSyncJob.household_id == household_id, SheetsSyncJob.expense_id == expense_id,
            SheetsSyncJob.status == JobStatus.QUEUED))
        for job in pending:
            job.status = JobStatus.CANCELLED
            job.finished_at = utcnow()
            job.last_error = "Superseded by a newer change"
    job = SheetsSyncJob(household_id=household_id, expense_id=expense_id, operation=op, status=JobStatus.QUEUED,
                        next_attempt_at=utcnow(), created_at=utcnow(), requested_by_id=requested_by_id)
    db.add(job)
    return job
