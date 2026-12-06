"""ML administration: the training switch, permissions-checked training requests,
job and model listings."""

from __future__ import annotations

import asyncio

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.timeutils import today, utcnow
from app.models import MLEvaluation, MLModel, MLPublication, MLSettings, MLTrainingJob
from app.models.enums import JobStatus
from app.services import abac_service, audit_service
from app.services.abac_service import Resource
from app.services.rbac_service import AuthContext


async def get_settings_row(db: AsyncSession, household_id: int) -> MLSettings:
    s = await db.scalar(select(MLSettings).where(MLSettings.household_id == household_id))
    if s is None:
        s = MLSettings(household_id=household_id, training_enabled=False, updated_at=utcnow())
        db.add(s)
        await db.flush()
    return s


def check_view(ctx: AuthContext) -> None:
    abac_service.authorize(ctx, Resource(type="ml", household_id=ctx.household_id), "view_admin")


async def update_settings(db: AsyncSession, ctx: AuthContext, *, training_enabled: bool | None,
                          scheduled_training_enabled: bool | None, schedule_interval_days: int | None,
                          ip: str = "") -> MLSettings:
    if not ctx.is_super_admin:
        raise Forbidden("Only the Super Admin can change ML training settings.")
    s = await get_settings_row(db, ctx.household_id)
    before = {"training_enabled": s.training_enabled, "scheduled": s.scheduled_training_enabled,
              "interval": s.schedule_interval_days}
    if training_enabled is not None:
        s.training_enabled = training_enabled
    if scheduled_training_enabled is not None:
        s.scheduled_training_enabled = scheduled_training_enabled
    if schedule_interval_days is not None:
        s.schedule_interval_days = max(7, min(365, schedule_interval_days))
    s.updated_by_id = ctx.user.id
    s.updated_at = utcnow()
    audit_service.log(db, "ml.settings_changed", actor=ctx.user, ip=ip, entity_type="ml_settings", entity_id=s.id,
                      details={"before": before, "after": {"training_enabled": s.training_enabled,
                                                           "scheduled": s.scheduled_training_enabled,
                                                           "interval": s.schedule_interval_days}})
    await db.commit()
    return s


async def readiness(db: AsyncSession, household_id: int) -> dict:
    """Is there enough real history to train? Same rules the training pipeline enforces."""
    from app.ml import data_validation, dataset

    tx = await dataset.transactions(db, household_id)
    cats = await dataset.categories(db, household_id)
    inactive = {c.name for c in cats.values() if not c.is_active}
    rep, _ = await asyncio.to_thread(data_validation.validate, tx, today(), inactive)
    return {"ready": rep.sufficient, "reasons": rep.reasons, "warnings": rep.warnings,
            "complete_months": rep.complete_months, "needed_months": data_validation.MIN_COMPLETE_MONTHS,
            "expenses": rep.training_transactions, "needed_expenses": data_validation.MIN_TRANSACTIONS}


async def request_training(db: AsyncSession, ctx: AuthContext, ip: str = "") -> MLTrainingJob:
    s = await get_settings_row(db, ctx.household_id)
    if not s.training_enabled:
        audit_service.log(db, "ml.training_denied", actor=ctx.user, ip=ip, details={"reason": "disabled"})
        await db.commit()
        raise Forbidden("ML training is currently disabled by the Super Admin.", code="TRAINING_DISABLED")
    abac_service.authorize(ctx, Resource(type="ml", household_id=ctx.household_id), "train")
    running = await db.scalar(select(MLTrainingJob).where(
        MLTrainingJob.household_id == ctx.household_id,
        MLTrainingJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING])))
    if running:
        raise Conflict("A training job is already queued or running.", details={"job_id": running.id})
    ready = await readiness(db, ctx.household_id)
    if not ready["ready"]:
        raise ValidationFailed("Not enough expense history to train a model yet. " + " ".join(ready["reasons"]),
                               code="NOT_ENOUGH_DATA", details=ready)
    job = MLTrainingJob(household_id=ctx.household_id, requested_by_id=ctx.user.id, trigger="manual",
                        status=JobStatus.QUEUED, stage="Queued", logs=[], created_at=utcnow())
    db.add(job)
    await db.flush()
    audit_service.log(db, "ml.training_requested", actor=ctx.user, ip=ip, entity_type="ml_job", entity_id=job.id)
    await db.commit()
    return job


async def get_job(db: AsyncSession, ctx: AuthContext, job_id: int) -> MLTrainingJob:
    job = await db.get(MLTrainingJob, job_id)
    if job is None or job.household_id != ctx.household_id:
        raise NotFound("Training job not found.")
    return job


async def list_jobs(db: AsyncSession, household_id: int, limit: int = 50) -> list[MLTrainingJob]:
    return list((await db.scalars(select(MLTrainingJob).where(MLTrainingJob.household_id == household_id)
                                  .order_by(MLTrainingJob.id.desc()).limit(limit))).unique())


async def evaluations(db: AsyncSession, model_id: int) -> dict:
    rows = await db.scalars(select(MLEvaluation).where(MLEvaluation.model_id == model_id))
    out = {}
    for r in rows:
        out[r.scope] = {"model": r.model_metrics, "baseline": r.baseline_metrics, "production": r.production_metrics,
                        "details": r.details}
    return out


async def publications(db: AsyncSession, household_id: int) -> list[MLPublication]:
    return list(await db.scalars(select(MLPublication).where(MLPublication.household_id == household_id)
                                 .order_by(MLPublication.id.desc()).limit(50)))


def model_out(m: MLModel) -> dict:
    metrics = m.metrics or {}
    return {
        "id": m.id, "version": m.version, "algorithm": m.algorithm, "status": m.status,
        "trained_by": m.trained_by.full_name if m.trained_by else None, "trained_at": m.trained_at,
        "dataset_start": m.dataset_start, "dataset_end": m.dataset_end, "recommendation": m.recommendation,
        "recommendation_reasons": m.recommendation_reasons, "metrics": metrics,
        "hyperparameters": m.hyperparameters, "feature_schema": m.feature_schema, "artifact_path": m.artifact_path,
        "checksum": m.checksum, "training_duration_s": m.training_duration_s, "published_at": m.published_at,
        "published_by": m.published_by.full_name if m.published_by else None, "review_note": m.review_note,
        "created_at": m.created_at, "training_job_id": m.training_job_id,
    }


def job_out(j: MLTrainingJob) -> dict:
    return {"id": j.id, "status": j.status, "progress": j.progress, "stage": j.stage, "trigger": j.trigger,
            "requested_by": j.requested_by.full_name if j.requested_by else "Scheduler", "logs": j.logs or [],
            "data_quality": j.data_quality, "model_id": j.model_id, "error": j.error, "created_at": j.created_at,
            "started_at": j.started_at, "finished_at": j.finished_at}
