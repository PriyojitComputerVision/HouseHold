"""Google Sheets, ML, predictions/recommendations, reports, audit log,
notifications and public config. Every non-public endpoint uses guard()."""

from __future__ import annotations

from datetime import date
from urllib.parse import quote

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.deps import DB, client_ip
from app.api.guards import ADMIN_UP, ANY_SIGNED_IN, SUPER, guard
from app.api.v1.serializers import jsonable
from app.core.config import get_settings
from app.core.timeutils import now_local, today
from app.integrations.google_sheets import sync_service
from app.ml import inference, publishing, recommendations, registry
from app.models import AuditLog
from app.models.enums import Perm
from app.services import ml_service, notification_service, report_service
from app.services.rbac_service import AuthContext

# ------------------------------------------------------------------ Google Sheets
sheets_router = APIRouter(prefix="/google-sheets", tags=["google-sheets"])
SheetsManage = guard("sheets", "manage", roles=ADMIN_UP, perm=Perm.SHEETS_MANAGE)


class SheetsConfigIn(BaseModel):
    enabled: bool
    spreadsheet_id: str | None = Field(default=None, max_length=300)
    auto_sync: bool = True
    all_in_one_sheet: bool = True
    monthly_sheets: bool = True


@sheets_router.get("/status")
async def sheets_status(db: DB, ctx: AuthContext = SheetsManage):
    return jsonable(await sync_service.status(db, ctx.household_id))


@sheets_router.put("/config")
async def sheets_config(body: SheetsConfigIn, request: Request, db: DB, ctx: AuthContext = SheetsManage):
    await sync_service.configure(db, ctx, enabled=body.enabled, spreadsheet_id=body.spreadsheet_id,
                                 auto_sync=body.auto_sync, all_in_one_sheet=body.all_in_one_sheet,
                                 monthly_sheets=body.monthly_sheets, ip=client_ip(request))
    return jsonable(await sync_service.status(db, ctx.household_id))


@sheets_router.post("/test")
async def sheets_test(db: DB, ctx: AuthContext = SheetsManage):
    return await sync_service.test_connection(db, ctx)


@sheets_router.post("/sync", status_code=202)
async def sheets_sync(request: Request, db: DB, ctx: AuthContext = SheetsManage):
    """Sync Now / Dump everything: rewrites the All Expenses sheet, monthly sheets and summaries."""
    job = await sync_service.request_sync(db, ctx, ip=client_ip(request))
    return {"job_id": job.id, "message": "Full sync queued. It runs in the background within a few seconds."}


@sheets_router.post("/retry-failed")
async def sheets_retry(db: DB, ctx: AuthContext = SheetsManage):
    return {"requeued": await sync_service.retry_failed(db, ctx)}


# ------------------------------------------------------------------ ML management
ml_router = APIRouter(prefix="/ml", tags=["ml"])
MLView = guard("ml", "view_admin", roles=ADMIN_UP)
MLTrain = guard("ml", "train", roles=ADMIN_UP, perm=Perm.ML_TRAIN)
MLPublish = guard("ml", "publish", roles=ADMIN_UP, perm=Perm.ML_PUBLISH)


class MLSettingsIn(BaseModel):
    training_enabled: bool | None = None
    scheduled_training_enabled: bool | None = None
    schedule_interval_days: int | None = Field(default=None, ge=7, le=365)


class ReviewIn(BaseModel):
    note: str | None = Field(default=None, max_length=1000)
    acknowledge_warnings: bool = False


class RollbackIn(BaseModel):
    target_model_id: int | None = None
    note: str | None = Field(default=None, max_length=1000)


def _settings_out(s) -> dict:
    return jsonable({"training_enabled": s.training_enabled, "scheduled_training_enabled": s.scheduled_training_enabled,
                     "schedule_interval_days": s.schedule_interval_days, "last_scheduled_run_at": s.last_scheduled_run_at,
                     "updated_at": s.updated_at})


@ml_router.get("/settings")
async def get_ml_settings(db: DB, ctx: AuthContext = MLView):
    s = await ml_service.get_settings_row(db, ctx.household_id)
    await db.commit()
    out = _settings_out(s)
    out["can_train"] = ctx.has(Perm.ML_TRAIN)
    out["can_publish"] = ctx.has(Perm.ML_PUBLISH)
    out["can_change_settings"] = ctx.is_super_admin
    return out


@ml_router.put("/settings")
async def put_ml_settings(body: MLSettingsIn, request: Request, db: DB,
                          ctx: AuthContext = guard("ml", "settings", roles=SUPER)):
    s = await ml_service.update_settings(db, ctx, training_enabled=body.training_enabled,
                                         scheduled_training_enabled=body.scheduled_training_enabled,
                                         schedule_interval_days=body.schedule_interval_days, ip=client_ip(request))
    return _settings_out(s)


@ml_router.post("/training", status_code=202)
async def start_training(request: Request, db: DB, ctx: AuthContext = MLTrain):
    job = await ml_service.request_training(db, ctx, ip=client_ip(request))
    return jsonable(ml_service.job_out(job))


@ml_router.get("/readiness")
async def training_readiness(db: DB, ctx: AuthContext = MLView):
    """How much expense history exists versus what training needs (the Train button uses this)."""
    return jsonable(await ml_service.readiness(db, ctx.household_id))


@ml_router.get("/training")
async def training_history(db: DB, ctx: AuthContext = MLView):
    return jsonable([ml_service.job_out(j) for j in await ml_service.list_jobs(db, ctx.household_id)])


@ml_router.get("/training/{job_id}")
async def training_job(job_id: int, db: DB, ctx: AuthContext = MLView):
    return jsonable(ml_service.job_out(await ml_service.get_job(db, ctx, job_id)))


@ml_router.get("/models")
async def list_models(db: DB, ctx: AuthContext = MLView):
    return jsonable([ml_service.model_out(m) for m in await registry.list_models(db, ctx.household_id)])


@ml_router.get("/models/{model_id}")
async def model_detail(model_id: int, db: DB, ctx: AuthContext = MLView):
    m = await registry.get(db, ctx.household_id, model_id)
    out = ml_service.model_out(m)
    out["evaluations"] = await ml_service.evaluations(db, m.id)
    return jsonable(out)


@ml_router.get("/models/{model_id}/evaluate")
async def model_evaluation(model_id: int, db: DB, ctx: AuthContext = MLView):
    m = await registry.get(db, ctx.household_id, model_id)
    return jsonable({"model": ml_service.model_out(m), "evaluations": await ml_service.evaluations(db, m.id)})


@ml_router.post("/models/{model_id}/publish")
async def publish_model(model_id: int, body: ReviewIn, db: DB, ctx: AuthContext = MLPublish):
    m = await publishing.publish(db, ctx, model_id, note=body.note, acknowledge_warnings=body.acknowledge_warnings)
    return jsonable(ml_service.model_out(m))


@ml_router.post("/models/{model_id}/reject")
async def reject_model(model_id: int, body: ReviewIn, db: DB, ctx: AuthContext = MLPublish):
    return jsonable(ml_service.model_out(await publishing.reject(db, ctx, model_id, body.note)))


@ml_router.post("/models/rollback")
async def rollback_model(body: RollbackIn, db: DB, ctx: AuthContext = MLPublish):
    return jsonable(ml_service.model_out(await publishing.rollback(db, ctx, body.target_model_id, body.note)))


@ml_router.get("/publications")
async def publications(db: DB, ctx: AuthContext = MLView):
    return jsonable(await ml_service.publications(db, ctx.household_id))


@ml_router.get("/predictions")
async def predictions(db: DB, ctx: AuthContext = guard("prediction", "view")):
    """Published-model forecast (or a clearly labelled baseline), anomalies included."""
    fc = await inference.forecast(db, ctx.household_id, persist=False)
    fc["anomalies"] = await inference.anomalies(db, ctx.household_id)
    return jsonable(fc)


@ml_router.get("/recommendations")
async def get_recommendations(db: DB, ctx: AuthContext = guard("recommendation", "view")):
    recs = await recommendations.latest(db, ctx.household_id)
    if not recs or recs[0].for_date != today():
        recs = await recommendations.generate(db, ctx.household_id)
    return jsonable(recs)


@ml_router.post("/recommendations/refresh")
async def refresh_recommendations(db: DB, ctx: AuthContext = guard("recommendation", "generate")):
    return jsonable(await recommendations.generate(db, ctx.household_id))


# ------------------------------------------------------------------ reports
reports_router = APIRouter(prefix="/reports", tags=["reports"])


@reports_router.get("")
async def report(db: DB, type: str = Query("monthly"), format: str = Query("json"), year: int | None = None,
                 month: int | None = Query(None, ge=1, le=12), scope: str = Query("mine", pattern="^(mine|household)$"),
                 ctx: AuthContext = guard("report", "own")):
    rep = await report_service.build(db, ctx, type, year=year, month=month, scope=scope)
    if format == "json":
        return jsonable({"title": rep.title, "subtitle": rep.subtitle, "columns": rep.columns, "rows": rep.rows,
                         "totals": rep.totals, "sections": rep.sections, "money_columns": sorted(rep.money_columns),
                         "generated_at": now_local()})
    data, media, filename = await report_service.render(rep, format)
    return Response(content=data, media_type=media, headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}", "Cache-Control": "no-store"})


@reports_router.get("/expenses.csv")
async def export_expenses(db: DB, year: int | None = None, month: int | None = Query(None, ge=1, le=12),
                          scope: str = Query("mine", pattern="^(mine|household)$"),
                          ctx: AuthContext = guard("expense", "export")):
    rep = await report_service.build(db, ctx, "expenses", year=year, month=month, scope=scope)
    data, media, filename = await report_service.render(rep, "csv")
    return Response(content=data, media_type=media,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


# ------------------------------------------------------------------ audit log
audit_router = APIRouter(prefix="/audit-logs", tags=["audit"])


@audit_router.get("")
async def audit_logs(db: DB, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                     action: str | None = None, date_from: date | None = None, date_to: date | None = None,
                     ctx: AuthContext = guard("audit", "view", roles=ADMIN_UP, perm=Perm.AUDIT_VIEW)):
    stmt = select(AuditLog)
    count = select(func.count(AuditLog.id))
    if not ctx.is_super_admin:
        stmt = stmt.where(AuditLog.household_id == ctx.household_id)
        count = count.where(AuditLog.household_id == ctx.household_id)
    if action:
        stmt = stmt.where(AuditLog.action.startswith(action))
        count = count.where(AuditLog.action.startswith(action))
    if date_from:
        stmt = stmt.where(func.date(AuditLog.created_at) >= date_from)
        count = count.where(func.date(AuditLog.created_at) >= date_from)
    if date_to:
        stmt = stmt.where(func.date(AuditLog.created_at) <= date_to)
        count = count.where(func.date(AuditLog.created_at) <= date_to)
    total = await db.scalar(count) or 0
    rows = await db.scalars(stmt.order_by(AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size))
    return jsonable({"items": list(rows), "total": total, "page": page, "page_size": page_size})


# ------------------------------------------------------------------ notifications
notifications_router = APIRouter(prefix="/notifications", tags=["notifications"])
OwnNotifications = guard("notification", "manage_own", roles=ANY_SIGNED_IN, allow_pending=True,
                         allow_password_change=True)


class ReadIn(BaseModel):
    ids: list[int] | None = None


@notifications_router.get("")
async def notifications(db: DB, unread_only: bool = False, ctx: AuthContext = OwnNotifications):
    items = await notification_service.list_for(db, ctx.user.id, unread_only)
    return jsonable({"items": items, "unread": await notification_service.unread_count(db, ctx.user.id)})


@notifications_router.get("/count")
async def notification_count(db: DB, ctx: AuthContext = OwnNotifications):
    return {"unread": await notification_service.unread_count(db, ctx.user.id)}


@notifications_router.post("/read")
async def mark_read(body: ReadIn, db: DB, ctx: AuthContext = OwnNotifications):
    await notification_service.mark_read(db, ctx.user.id, body.ids)
    await db.commit()
    return {"unread": await notification_service.unread_count(db, ctx.user.id)}


# ------------------------------------------------------------------ public config (no auth)
config_router = APIRouter(prefix="/config", tags=["config"])


@config_router.get("/public")
async def public_config():
    s = get_settings()
    t = now_local()
    return {"app_name": s.app_name, "timezone": s.app_timezone, "today": t.date().isoformat(), "now": t.isoformat(),
            "currency": s.default_currency, "google_client_id": s.google_client_id,
            "neon_auth_url": s.neon_auth_url if s.neon_auth_enabled else None,
            "remember_me_days": s.remember_me_days, "password_min_length": s.password_min_length,
            "max_receipt_mb": s.max_receipt_mb}
