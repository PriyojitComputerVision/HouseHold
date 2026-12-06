"""Training job orchestration (runs in the background worker, never inside an HTTP request).

Stages: check switch → validate data → features → rolling-origin evaluation vs
baseline and production → train final LightGBM model → save artifact → register
version → evaluation report → AWAITING_APPROVAL. CPU-heavy steps run in threads.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutils import today, utcnow
from app.ml import data_validation, dataset, evaluation, registry, training
from app.ml.feature_engineering import FEATURES, build_features, feature_matrix, schema
from app.ml.preprocessing import monthly_panel
from app.models import MLEvaluation, MLModel, MLSettings, MLTrainingJob
from app.models.enums import JobStatus, ModelRecommendation, ModelStatus
from app.services import audit_service, notification_service

log = logging.getLogger("app.ml")


async def _progress(db: AsyncSession, job: MLTrainingJob, pct: int, stage: str, message: str | None = None) -> None:
    job.progress = pct
    job.stage = stage
    logs = list(job.logs or [])
    logs.append({"at": utcnow().isoformat(), "stage": stage, "message": message or stage})
    job.logs = logs
    await db.commit()


def _evaluate_and_train(clean: pd.DataFrame, budgets: dict, prod_booster, prod_model_meta: dict | None) -> dict:
    """Pure computation (thread). Returns everything needed to register the model."""
    t0 = time.perf_counter()
    panel = monthly_panel(clean)
    cats = sorted(int(c) for c in panel["category_id"].unique())
    feat = build_features(panel, cats, budgets)
    params = training.default_params(len(feat))

    prod_end = prod_features = prod_categories = None
    if prod_model_meta:
        prod_end = pd.Timestamp(prod_model_meta["dataset_end"]).to_period("M").to_timestamp()
        prod_features = prod_model_meta["features"]
        prod_categories = prod_model_meta["categories"]
    rolling = training.rolling_origin(feat, params, prod_booster, prod_end, prod_features, prod_categories)
    rows = rolling.rows

    cat_model = evaluation.metrics(rows["actual"], rows["model"])
    cat_base = evaluation.metrics(rows["actual"], rows["baseline"])
    ta, tm = training.totals(rows, "model") if len(rows) else (np.array([]), np.array([]))
    _, tb = training.totals(rows, "baseline") if len(rows) else (None, np.array([]))
    tot_model = evaluation.metrics(ta, tm)
    tot_base = evaluation.metrics(ta, tb)

    production = None
    if prod_model_meta:
        prod_rows = rows[rows["production"].notna()] if len(rows) else rows
        if len(prod_rows):
            pa, pp = training.totals(prod_rows, "production")
            ma, mm = training.totals(prod_rows, "model")
            production = {
                "comparable": True, "version": prod_model_meta["version"], "months": int(prod_rows["month"].nunique()),
                "category": evaluation.metrics(prod_rows["actual"], prod_rows["production"]),
                "category_new_model": evaluation.metrics(prod_rows["actual"], prod_rows["model"]),
                "total": evaluation.metrics(pa, pp), "total_new_model": evaluation.metrics(ma, mm),
            }
        else:
            production = {"comparable": False, "version": prod_model_meta["version"],
                          "note": "the production model was trained on all validation months, so comparing it "
                                  "would be unfair (it has already seen them)"}

    per_category = []
    for cid, grp in rows.groupby("category_id") if len(rows) else []:
        mm_ = evaluation.metrics(grp["actual"], grp["model"])
        mb_ = evaluation.metrics(grp["actual"], grp["baseline"])
        per_category.append({"category_id": int(cid), "model_wape": mm_["wape"], "baseline_wape": mb_["wape"],
                             "model_mae": mm_["mae"], "baseline_mae": mb_["mae"], "n": mm_["n"],
                             "actual_total": mm_.get("actual_total")})

    # Uncertainty from out-of-sample errors (only used when enough evidence exists).
    uncertainty = {"total_folds": len(rolling.folds), "validation_rows": int(len(rows))}
    # 95% prediction intervals: split-conformal quantile of out-of-sample relative errors.
    uncertainty["level"] = evaluation.CI_LEVEL
    uncertainty["method"] = "split-conformal (finite-sample corrected) on rolling-origin validation errors"
    if len(rolling.folds) >= 2 and len(ta):
        rel = np.abs(tm - ta) / np.maximum(ta, 1)
        uncertainty["total_rel_error_q95"] = round(evaluation.conformal_quantile(rel), 4)
    if len(rows) >= 20:
        rel_c = np.abs(rows["model"] - rows["actual"]) / np.maximum(rows["actual"].abs(), 1)
        uncertainty["category_rel_error_q95"] = round(evaluation.conformal_quantile(rel_c), 4)

    train_rows = training.trainable_rows(feat)
    final = training.fit(feature_matrix(train_rows), train_rows["amount"], params)
    importance = training.shap_importance(final, feature_matrix(train_rows))
    curve = training.loss_curve(feat, params)
    model_text = final.booster_.model_to_string()
    return {
        "params": params, "categories": cats, "folds": rolling.folds, "cat_model": cat_model, "cat_baseline": cat_base,
        "total_model": tot_model, "total_baseline": tot_base, "production": production, "per_category": per_category,
        "uncertainty": uncertainty, "importance": importance, "model_text": model_text, "loss_curve": curve,
        "train_rows": int(len(train_rows)), "validation_rows": int(len(rows)),
        "train_start": train_rows["month"].min(), "train_end": train_rows["month"].max(),
        "validation_months": [f["month"] for f in rolling.folds], "duration": time.perf_counter() - t0,
    }


async def run_training_job(db: AsyncSession, job_id: int) -> None:
    job = await db.get(MLTrainingJob, job_id)
    if job is None:
        return
    hid = job.household_id
    settings = await db.scalar(select(MLSettings).where(MLSettings.household_id == hid))
    if settings is None or not settings.training_enabled:
        job.status = JobStatus.CANCELLED
        job.stage = "Cancelled: ML training is disabled"
        job.finished_at = utcnow()
        await db.commit()
        return

    model = MLModel(household_id=hid, version=await registry.next_version(db, hid), status=ModelStatus.DRAFT,
                    trained_by_id=job.requested_by_id, training_job_id=job.id, created_at=utcnow())
    db.add(model)
    await db.flush()
    job.model_id = model.id
    started = time.perf_counter()
    try:
        await _progress(db, job, 5, "Loading records from the database")
        tx = await dataset.transactions(db, hid)
        cats = await dataset.categories(db, hid)
        inactive = {c.name for c in cats.values() if not c.is_active}
        await _progress(db, job, 15, "Validating training data", f"{len(tx)} expenses loaded")
        report, clean = await asyncio.to_thread(data_validation.validate, tx, today(), inactive)
        job.data_quality = report.to_dict()
        if not report.sufficient:
            model.status = ModelStatus.FAILED
            model.recommendation = ModelRecommendation.INSUFFICIENT_DATA
            model.recommendation_reasons = report.reasons
            model.metrics = {"data_quality": report.to_dict()}
            job.status = JobStatus.SUCCEEDED
            job.progress = 100
            job.stage = "Insufficient data - no model trained; the labelled baseline stays in use"
            job.finished_at = utcnow()
            await _progress(db, job, 100, job.stage, "; ".join(report.reasons))
            return

        model.status = ModelStatus.TRAINING
        await _progress(db, job, 30, "Feature engineering and rolling-origin evaluation",
                        f"{report.complete_months} complete months, {report.categories} categories")
        months_needed = [(m.year, m.month) for m in pd.date_range(
            clean["month"].min(), clean["month"].max(), freq="MS")]
        budgets = await dataset.budgets(db, hid, months_needed)

        prod = await registry.published(db, hid)
        prod_booster = prod_meta = None
        if prod is not None and prod.feature_schema:
            try:
                prod_booster = await registry.load_booster(prod)
                prod_meta = {"version": prod.version, "dataset_end": prod.dataset_end,
                             "features": prod.feature_schema.get("features"),
                             "categories": prod.feature_schema.get("categories")}
            except registry.ArtifactError as exc:
                log.warning("Production model could not be loaded for comparison: %s", exc)

        await _progress(db, job, 45, "Training LightGBM (validation windows + final model)")
        result = await asyncio.to_thread(_evaluate_and_train, clean, budgets, prod_booster, prod_meta)

        await _progress(db, job, 85, "Evaluating and saving the model artifact")
        unreliable_share = (len(report.unreliable_categories) / report.categories) if report.categories else 1
        rec, reasons = evaluation.recommend(
            data_sufficient=True, folds=result["folds"], cat_model=result["cat_model"],
            cat_baseline=result["cat_baseline"], total_model=result["total_model"],
            total_baseline=result["total_baseline"], production=result["production"],
            unreliable_share=unreliable_share, validation_rows=result["validation_rows"])
        dataset_start = date.fromisoformat(report.first_date) if report.first_date else None
        dataset_end = (result["train_end"] + pd.offsets.MonthEnd(0)).date()
        fschema = schema(result["categories"])
        meta = {"version": model.version, "household_id": hid, "features": FEATURES, "schema": fschema,
                "params": result["params"], "dataset_start": str(dataset_start), "dataset_end": str(dataset_end),
                "trained_at": utcnow().isoformat()}
        path, checksum = await registry.save_artifact(hid, model.version, result["model_text"], meta)

        model.status = ModelStatus.EVALUATED
        model.trained_at = utcnow()
        model.dataset_start, model.dataset_end = dataset_start, dataset_end
        model.feature_schema = fschema
        model.hyperparameters = result["params"]
        model.artifact_path, model.checksum = path, checksum
        model.recommendation, model.recommendation_reasons = rec, reasons
        model.training_duration_s = round(time.perf_counter() - started, 2)
        name_of = {cid: c.name for cid, c in cats.items()}
        for pc in result["per_category"]:
            pc["category"] = name_of.get(pc["category_id"], str(pc["category_id"]))
        model.metrics = {
            "category": result["cat_model"], "category_baseline": result["cat_baseline"],
            "total": result["total_model"], "total_baseline": result["total_baseline"],
            "improvement_category_pct": evaluation.improvement(result["cat_model"].get("wape"), result["cat_baseline"].get("wape")),
            "improvement_total_pct": evaluation.improvement(result["total_model"].get("wape"), result["total_baseline"].get("wape")),
            "production": result["production"], "train_rows": result["train_rows"],
            "validation_rows": result["validation_rows"], "validation_months": result["validation_months"],
            "training_period": f"{result['train_start']:%B %Y} – {result['train_end']:%B %Y}",
            "feature_count": len(FEATURES), "baseline": training.BASELINE_NAME,
            "uncertainty": result["uncertainty"], "data_quality": report.to_dict(),
            "loss_curve": result["loss_curve"],
        }
        now = utcnow()
        db.add_all([
            MLEvaluation(model_id=model.id, scope="category", model_metrics=result["cat_model"],
                         baseline_metrics=result["cat_baseline"],
                         production_metrics=(result["production"] or {}).get("category"), created_at=now),
            MLEvaluation(model_id=model.id, scope="total", model_metrics=result["total_model"],
                         baseline_metrics=result["total_baseline"],
                         production_metrics=(result["production"] or {}).get("total"), created_at=now),
            MLEvaluation(model_id=model.id, scope="folds", details=result["folds"], created_at=now),
            MLEvaluation(model_id=model.id, scope="per_category", details=result["per_category"], created_at=now),
            MLEvaluation(model_id=model.id, scope="feature_importance", details=result["importance"], created_at=now),
        ])
        model.status = ModelStatus.AWAITING_APPROVAL
        job.status = JobStatus.SUCCEEDED
        job.finished_at = utcnow()
        audit_service.log(db, "ml.training_completed", household_id=hid, entity_type="ml_model", entity_id=model.id,
                          details={"version": model.version, "recommendation": rec, "job_id": job.id})
        if job.requested_by_id:
            await notification_service.notify(db, job.requested_by_id, "ml.trained",
                                              f"Model v{model.version} trained: {rec.replace('_', ' ').title()}",
                                              "Review the evaluation report before publishing.", household_id=hid,
                                              link="/ml-management.html")
        await _progress(db, job, 100, "Completed - awaiting approval",
                        f"Model v{model.version}: {rec}; category WAPE {result['cat_model'].get('wape')}%")
    except Exception as exc:
        log.exception("ML training job %s failed", job_id)
        await db.rollback()
        job = await db.get(MLTrainingJob, job_id)
        failed_model = await db.get(MLModel, model.id)
        if failed_model is not None:
            failed_model.status = ModelStatus.FAILED
        job.status = JobStatus.FAILED
        job.error = str(exc)[:2000]
        job.finished_at = utcnow()
        await _progress(db, job, job.progress, "Failed", str(exc)[:500])
