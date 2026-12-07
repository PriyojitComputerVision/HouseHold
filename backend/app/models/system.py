from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, JSONText, Money, TimestampMixin, UTCDateTime


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    household_id: Mapped[int | None] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    link: Mapped[str | None] = mapped_column(String(200), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    __table_args__ = (UniqueConstraint("user_id", "dedupe_key"),)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_logs_household_at", "household_id", "created_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    actor_user_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    household_id: Mapped[int | None] = mapped_column(ForeignKey("households.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(60), nullable=False, index=True)
    entity_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    details: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    value: Mapped[dict | list | str | int | bool | None] = mapped_column(JSONText, nullable=True)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


# ---------------------------------------------------------------- Google Sheets
class GoogleSheetsConfig(Base, TimestampMixin):
    __tablename__ = "google_sheets_config"
    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), unique=True, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auto_sync: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Keep one "All Expenses" worksheet with every expense (all months) up to date.
    all_in_one_sheet: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Also maintain one worksheet per month ("December 2026", ...).
    monthly_sheets: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    spreadsheet_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    last_success_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_error_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # Checkpoint: {sheet title: fingerprint of the content last written}; unchanged sheets are skipped.
    sheet_checkpoints: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class SheetsSyncJob(Base):
    __tablename__ = "sheets_sync_jobs"
    __table_args__ = (Index("ix_sheets_sync_jobs_status_next", "status", "next_attempt_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False)
    expense_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # no FK: deletions must still sync
    operation: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="QUEUED", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=6, nullable=False)
    next_attempt_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class SheetsExpenseMap(Base):
    """Which worksheet each expense currently lives in (handles month changes)."""

    __tablename__ = "sheets_expense_map"
    expense_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False)
    sheet_title: Mapped[str] = mapped_column(String(60), nullable=False)
    synced_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


# ---------------------------------------------------------------- Machine learning
class MLSettings(Base):
    __tablename__ = "ml_settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), unique=True, nullable=False)
    training_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    scheduled_training_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    schedule_interval_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False)
    last_scheduled_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    # First month that counts for forecasts, training, tips and trend charts (earlier months are ignored).
    history_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Individual months an admin chose to ignore the same way: ["2026-03", ...]
    ignored_months: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    # Admin assumptions: inflation (% a year) and expected yearly returns per investment type (overrides only).
    inflation_pct: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    return_rates: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class MLTrainingJob(Base):
    __tablename__ = "ml_training_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False, index=True)
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    trigger: Mapped[str] = mapped_column(String(16), default="manual", nullable=False)
    status: Mapped[str] = mapped_column(String(12), default="QUEUED", nullable=False, index=True)
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    stage: Mapped[str] = mapped_column(String(80), default="Queued", nullable=False)
    logs: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    data_quality: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    model_id: Mapped[int | None] = mapped_column(ForeignKey("ml_models.id", ondelete="SET NULL"))
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    requested_by = relationship("User", lazy="joined")


class MLModel(Base):
    __tablename__ = "ml_models"
    __table_args__ = (
        UniqueConstraint("household_id", "version"),
        # At most one production model per household, enforced by the database.
        Index("uq_ml_models_one_published", "household_id", unique=True,
              postgresql_where=text("status = 'PUBLISHED'")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    algorithm: Mapped[str] = mapped_column(String(40), default="LightGBM", nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="DRAFT", nullable=False, index=True)
    trained_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    trained_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    dataset_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    dataset_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    feature_schema: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    hyperparameters: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    metrics: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    recommendation: Mapped[str | None] = mapped_column(String(30), nullable=True)
    recommendation_reasons: Mapped[list | None] = mapped_column(JSONText, nullable=True)
    artifact_path: Mapped[str | None] = mapped_column(String(300), nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    training_duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    training_job_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    published_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    trained_by = relationship("User", foreign_keys=[trained_by_id], lazy="joined")
    published_by = relationship("User", foreign_keys=[published_by_id], lazy="joined")


class MLEvaluation(Base):
    __tablename__ = "ml_evaluations"
    id: Mapped[int] = mapped_column(primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("ml_models.id", ondelete="CASCADE"), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(20), nullable=False)  # total | category | per_category | folds
    model_metrics: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    baseline_metrics: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    production_metrics: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    details: Mapped[dict | list | None] = mapped_column(JSONText, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class MLPublication(Base):
    __tablename__ = "ml_publications"
    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False, index=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("ml_models.id", ondelete="CASCADE"), nullable=False)
    previous_model_id: Mapped[int | None] = mapped_column(ForeignKey("ml_models.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(16), nullable=False)  # PUBLISH | ROLLBACK
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class MLPrediction(Base):
    __tablename__ = "ml_predictions"
    __table_args__ = (Index("ix_ml_predictions_household_target", "household_id", "target_year", "target_month"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False)
    model_id: Mapped[int | None] = mapped_column(ForeignKey("ml_models.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(String(20), nullable=False)  # model | baseline
    target_year: Mapped[int] = mapped_column(Integer, nullable=False)
    target_month: Mapped[int] = mapped_column(Integer, nullable=False)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="CASCADE"))
    predicted_amount: Mapped[Decimal] = mapped_column(Money(), nullable=False)
    lower_amount: Mapped[Decimal | None] = mapped_column(Money(), nullable=True)
    upper_amount: Mapped[Decimal | None] = mapped_column(Money(), nullable=True)
    generated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    batch_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)


class MLRecommendation(Base, TimestampMixin):
    __tablename__ = "ml_recommendations"
    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False, index=True)
    batch_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    severity: Mapped[str] = mapped_column(String(12), default="info", nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    explanation: Mapped[str] = mapped_column(Text, nullable=False)
    supporting_data: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="SET NULL"))
    category_name: Mapped[str | None] = mapped_column(String(80), nullable=True)
    comparison_period: Mapped[str | None] = mapped_column(String(120), nullable=True)
    suggested_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    confidence: Mapped[str | None] = mapped_column(String(200), nullable=True)
    source: Mapped[str] = mapped_column(String(80), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    for_date: Mapped[date] = mapped_column(Date, nullable=False)
