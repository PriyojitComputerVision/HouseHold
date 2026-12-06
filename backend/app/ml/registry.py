"""Model registry: versioned artifacts on persistent local storage with checksums."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.core.storage import ObjectNotFound, StorageError, storage
from app.models import MLModel
from app.models.enums import ModelStatus

log = logging.getLogger("app.ml")
_cache: dict[tuple[int, str], object] = {}


class ArtifactError(Exception):
    pass


def artifact_key(household_id: int, version: int, name: str = "model.txt") -> str:
    return f"models/household_{household_id}/v{version:04d}/{name}"


async def save_artifact(household_id: int, version: int, model_text: str, meta: dict) -> tuple[str, str]:
    """Persist model + metadata to storage; returns (storage key, sha256 checksum)."""
    data = model_text.encode("utf-8")
    key = artifact_key(household_id, version)
    await storage().put(key, data, "text/plain")
    await storage().put(artifact_key(household_id, version, "meta.json"),
                        json.dumps(meta, indent=2, default=str).encode("utf-8"), "application/json")
    return key, hashlib.sha256(data).hexdigest()


def _booster_from(data: bytes, model: MLModel):
    import lightgbm as lgb

    if hashlib.sha256(data).hexdigest() != model.checksum:
        raise ArtifactError(f"Checksum mismatch for model v{model.version} - artifact may be corrupted")
    return lgb.Booster(model_str=data.decode("utf-8"))


async def load_booster(model: MLModel):
    key = (model.id, model.checksum or "")
    if key not in _cache:
        if not model.artifact_path:
            raise ArtifactError("Model has no artifact")
        try:
            data = await storage().get(model.artifact_path)
            _cache[key] = await asyncio.to_thread(_booster_from, data, model)
        except (ObjectNotFound, StorageError) as exc:
            log.error("Failed to load model %s: %s", model.id, exc)
            raise ArtifactError(f"Model artifact unavailable: {exc}") from exc
        except ArtifactError as exc:
            log.error("Failed to load model %s: %s", model.id, exc)
            raise
    return _cache[key]


async def next_version(db: AsyncSession, household_id: int) -> int:
    v = await db.scalar(select(func.max(MLModel.version)).where(MLModel.household_id == household_id))
    return (v or 0) + 1


async def published(db: AsyncSession, household_id: int) -> MLModel | None:
    return await db.scalar(select(MLModel).where(MLModel.household_id == household_id,
                                                 MLModel.status == ModelStatus.PUBLISHED))


async def get(db: AsyncSession, household_id: int, model_id: int) -> MLModel:
    m = await db.get(MLModel, model_id)
    if m is None or m.household_id != household_id:
        raise NotFound("Model not found.")
    return m


async def list_models(db: AsyncSession, household_id: int) -> list[MLModel]:
    return list((await db.scalars(select(MLModel).where(MLModel.household_id == household_id)
                                  .order_by(MLModel.version.desc()))).unique())
