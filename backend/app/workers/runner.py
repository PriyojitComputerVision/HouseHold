"""In-process asyncio background worker (no Redis/Celery needed).

Jobs live in database tables, so they survive restarts. Each job is *claimed* with
an atomic conditional UPDATE, so running several app processes is still safe.

Loops:
* ML training jobs (CPU work in threads, never inside HTTP requests)
* Google Sheets sync jobs (with exponential-backoff retries)
* Recurring expense generation (on start-up and every hour)
* Scheduled ML training (only when the switch AND schedule are enabled)
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.timeutils import utcnow
from app.database.session import SessionLocal
from app.models import MLSettings, MLTrainingJob, SheetsSyncJob
from app.models.enums import JobStatus

log = logging.getLogger("app.worker")


async def _claim(db, model, job_id: int) -> bool:
    res = await db.execute(update(model).where(model.id == job_id, model.status == JobStatus.QUEUED)
                           .values(status=JobStatus.RUNNING, started_at=utcnow()))
    await db.commit()
    return (res.rowcount or 0) == 1


async def process_training_jobs() -> int:
    from app.ml.pipeline import run_training_job

    done = 0
    async with SessionLocal() as db:
        ids = list(await db.scalars(select(MLTrainingJob.id).where(MLTrainingJob.status == JobStatus.QUEUED)
                                    .order_by(MLTrainingJob.id).limit(2)))
    for job_id in ids:
        async with SessionLocal() as db:
            if not await _claim(db, MLTrainingJob, job_id):
                continue
            await run_training_job(db, job_id)
            done += 1
    return done


async def process_sheets_jobs(limit: int = 500) -> int:
    """Batch queued Google Sheets changes: every household with due changes gets ONE batched sync.

    Edits made in a burst are collected for ``sheets_batch_window_seconds`` after the last one, so twenty
    quick changes cost one sync (about 3 write requests) instead of twenty. Full syncs ("Sync now" and the
    nightly refresh) run straight away. A household whose jobs are backing off after an error waits.
    """
    from collections import defaultdict

    from app.integrations.google_sheets.sync_service import process_household
    from app.models.enums import SyncOp

    window = timedelta(seconds=get_settings().sheets_batch_window_seconds)
    now = utcnow()
    async with SessionLocal() as db:
        queued = list(await db.scalars(select(SheetsSyncJob).where(SheetsSyncJob.status == JobStatus.QUEUED)
                                       .order_by(SheetsSyncJob.id).limit(limit)))
    by_household: dict[int, list[SheetsSyncJob]] = defaultdict(list)
    for job in queued:
        by_household[job.household_id].append(job)
    done = 0
    for household_id, jobs in by_household.items():
        if any(j.next_attempt_at > now for j in jobs):
            continue  # backing off after an error (e.g. Google's rate limit)
        full = any(j.operation == SyncOp.FULL_RESYNC for j in jobs)
        if not full and max(j.created_at for j in jobs) > now - window:
            continue  # still collecting a burst of edits
        async with SessionLocal() as db:
            claimed = [j.id for j in jobs if await _claim(db, SheetsSyncJob, j.id)]
            if not claimed:
                continue
            rows = list(await db.scalars(select(SheetsSyncJob).where(SheetsSyncJob.id.in_(claimed))))
            await process_household(db, household_id, rows)
            done += len(rows)
    return done


async def generate_recurring() -> int:
    from app.services.recurring_service import generate_due

    async with SessionLocal() as db:
        return await generate_due(db)


async def birthday_reminders() -> int:
    from app.services import birthday_service

    async with SessionLocal() as db:
        return await birthday_service.send_reminders(db)


async def nightly_sheets_sync() -> int:
    """Every household with Google Sheets turned on gets one full sync per IST day, from 12 AM IST.
    The worker checks every hour, so if the server was asleep at midnight it runs on the next check."""
    from datetime import datetime, time

    from app.core.timeutils import app_tz, today
    from app.integrations.google_sheets.queue import enqueue
    from app.models import GoogleSheetsConfig
    from app.models.enums import SyncOp

    midnight = datetime.combine(today(), time(0, 0), tzinfo=app_tz())
    queued = 0
    async with SessionLocal() as db:
        cfgs = list(await db.scalars(select(GoogleSheetsConfig).where(GoogleSheetsConfig.enabled.is_(True),
                                                                      GoogleSheetsConfig.spreadsheet_id.is_not(None))))
        for cfg in cfgs:
            done_today = await db.scalar(select(SheetsSyncJob.id).where(
                SheetsSyncJob.household_id == cfg.household_id, SheetsSyncJob.operation == SyncOp.FULL_RESYNC,
                SheetsSyncJob.created_at >= midnight).limit(1))
            if done_today is None and await enqueue(db, cfg.household_id, SyncOp.FULL_RESYNC, force=True):
                queued += 1
        await db.commit()
    if queued:
        log.info("Nightly Google Sheets sync queued for %s household(s)", queued)
    return queued


async def retry_failed_sheets() -> int:
    """Every hour, put failed Google Sheets jobs back in the queue so their data is rewritten
    (one batched sync per household; a success marks the rest of the failed ones done too)."""
    async with SessionLocal() as db:
        res = await db.execute(update(SheetsSyncJob).where(SheetsSyncJob.status == JobStatus.FAILED)
                               .values(status=JobStatus.QUEUED, attempts=0, next_attempt_at=utcnow(),
                                       finished_at=None))
        await db.commit()
        return res.rowcount or 0


async def schedule_training() -> int:
    """Queue scheduled training only if training AND scheduling are enabled."""
    created = 0
    async with SessionLocal() as db:
        for s in await db.scalars(select(MLSettings).where(MLSettings.training_enabled.is_(True),
                                                           MLSettings.scheduled_training_enabled.is_(True))):
            due = s.last_scheduled_run_at is None or s.last_scheduled_run_at + timedelta(
                days=s.schedule_interval_days) <= utcnow()
            if not due:
                continue
            busy = await db.scalar(select(MLTrainingJob.id).where(
                MLTrainingJob.household_id == s.household_id,
                MLTrainingJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])))
            if busy:
                continue
            from app.services import ml_service

            if not (await ml_service.readiness(db, s.household_id))["ready"]:
                # Not enough data yet: check again in a day instead of training on too little history.
                s.last_scheduled_run_at = utcnow() - timedelta(days=s.schedule_interval_days - 1)
                continue
            db.add(MLTrainingJob(household_id=s.household_id, trigger="scheduled", status=JobStatus.QUEUED,
                                 stage="Queued (scheduled)", logs=[], created_at=utcnow()))
            s.last_scheduled_run_at = utcnow()
            created += 1
        await db.commit()
    return created


async def recover_stale_jobs() -> None:
    """Jobs left RUNNING by a crash/restart are marked failed (training) or re-queued (sync)."""
    async with SessionLocal() as db:
        await db.execute(update(MLTrainingJob).where(MLTrainingJob.status == JobStatus.RUNNING)
                         .values(status=JobStatus.FAILED, error="Interrupted by a server restart",
                                 finished_at=utcnow()))
        await db.execute(update(SheetsSyncJob).where(SheetsSyncJob.status == JobStatus.RUNNING)
                         .values(status=JobStatus.QUEUED))
        await db.commit()


class Worker:
    def __init__(self) -> None:
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self._last_hourly = None

    async def _tick(self) -> None:
        for name, fn in (("sheets", process_sheets_jobs), ("training", process_training_jobs)):
            try:
                await fn()
            except Exception:
                log.exception("Worker task %s failed", name)
        now = utcnow()
        if self._last_hourly is None or now - self._last_hourly >= timedelta(hours=1):
            self._last_hourly = now
            for name, fn in (("recurring", generate_recurring), ("schedule", schedule_training),
                             ("birthdays", birthday_reminders), ("sheets-nightly", nightly_sheets_sync),
                             ("sheets-retry", retry_failed_sheets)):
                try:
                    await fn()
                except Exception:
                    log.exception("Worker task %s failed", name)

    async def _run(self) -> None:
        interval = get_settings().worker_poll_seconds
        try:
            await recover_stale_jobs()
        except Exception:
            log.exception("Could not recover stale jobs")
        while not self._stop.is_set():
            await self._tick()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except TimeoutError:
                pass

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name="background-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=30)
            except TimeoutError:
                log.warning("Background worker did not stop in time; cancelling")
                self._task.cancel()
