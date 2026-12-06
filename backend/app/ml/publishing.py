"""Model approval, publication and rollback. A trained model never replaces the
production model automatically; publishing is an explicit, audited, atomic action."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, ValidationFailed
from app.core.timeutils import utcnow
from app.ml import registry
from app.models import MLModel, MLPublication
from app.models.enums import ModelRecommendation, ModelStatus
from app.services import abac_service, audit_service
from app.services.abac_service import Resource
from app.services.rbac_service import AuthContext

RISKY = {ModelRecommendation.NOT_RECOMMENDED, ModelRecommendation.INSUFFICIENT_DATA}


def _check(ctx: AuthContext) -> None:
    abac_service.authorize(ctx, Resource(type="ml", household_id=ctx.household_id), "publish")


async def _activate(db: AsyncSession, ctx: AuthContext, model: MLModel, action: str, note: str | None) -> MLModel:
    """Single transaction: archive the current production model, publish the new one,
    record the publication. Either everything is committed or nothing is."""
    await registry.load_booster(model)  # verify artifact + checksum before switching
    current = await registry.published(db, ctx.household_id)
    if current and current.id == model.id:
        raise Conflict("This model is already the production model.")
    if current:
        current.status = ModelStatus.ARCHIVED
        await db.flush()  # free the single PUBLISHED slot before activating the new model
    model.status = ModelStatus.PUBLISHED
    model.published_at = utcnow()
    model.published_by_id = ctx.user.id
    db.add(MLPublication(household_id=ctx.household_id, model_id=model.id, previous_model_id=current.id if current else None,
                         action=action, actor_id=ctx.user.id, note=note, created_at=utcnow()))
    audit_service.log(db, f"ml.{action.lower()}", actor=ctx.user, entity_type="ml_model", entity_id=model.id,
                      details={"version": model.version, "previous": current.version if current else None, "note": note})
    await db.commit()
    return model


async def publish(db: AsyncSession, ctx: AuthContext, model_id: int, *, note: str | None,
                  acknowledge_warnings: bool) -> MLModel:
    _check(ctx)
    model = await registry.get(db, ctx.household_id, model_id)
    if model.status != ModelStatus.AWAITING_APPROVAL:
        raise Conflict(f"Only models awaiting approval can be published (this one is {model.status}).")
    if model.recommendation in RISKY and not acknowledge_warnings:
        raise ValidationFailed(f"This model is marked {model.recommendation}. Confirm that you have reviewed the "
                               "evaluation to publish it anyway.", code="ACKNOWLEDGEMENT_REQUIRED")
    model.reviewed_by_id = ctx.user.id
    model.review_note = note
    return await _activate(db, ctx, model, "PUBLISH", note)


async def reject(db: AsyncSession, ctx: AuthContext, model_id: int, note: str | None) -> MLModel:
    _check(ctx)
    model = await registry.get(db, ctx.household_id, model_id)
    if model.status not in (ModelStatus.AWAITING_APPROVAL, ModelStatus.EVALUATED):
        raise Conflict("Only models awaiting approval can be rejected.")
    model.status = ModelStatus.REJECTED
    model.reviewed_by_id = ctx.user.id
    model.review_note = note
    audit_service.log(db, "ml.reject", actor=ctx.user, entity_type="ml_model", entity_id=model.id,
                      details={"version": model.version, "note": note})
    await db.commit()
    return model


async def rollback(db: AsyncSession, ctx: AuthContext, target_model_id: int | None, note: str | None) -> MLModel:
    """Restore a previously published (now ARCHIVED) model. Without a target, the
    model that was in production before the current one is restored."""
    _check(ctx)
    if target_model_id is None:
        current = await registry.published(db, ctx.household_id)
        if current is None:
            raise Conflict("There is no production model to roll back from.")
        from sqlalchemy import select

        pub = await db.scalar(select(MLPublication).where(MLPublication.model_id == current.id)
                              .order_by(MLPublication.id.desc()))
        if pub is None or pub.previous_model_id is None:
            raise Conflict("There is no earlier production model to roll back to.")
        target_model_id = pub.previous_model_id
    target = await registry.get(db, ctx.household_id, target_model_id)
    if target.status != ModelStatus.ARCHIVED or target.published_at is None:
        raise Conflict("You can only roll back to a model that was previously in production.")
    return await _activate(db, ctx, target, "ROLLBACK", note)
