from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.timeutils import utcnow
from app.models import AuditLog, User


def log(db: AsyncSession, action: str, *, actor: User | None = None, household_id: int | None = None,
        entity_type: str | None = None, entity_id: Any = None, details: dict | None = None,
        ip: str | None = None) -> AuditLog:
    """Add an audit record to the current transaction (caller commits)."""
    entry = AuditLog(
        actor_id=actor.id if actor else None,
        actor_user_id=actor.user_id if actor else None,
        household_id=household_id if household_id is not None else (actor.household_id if actor else None),
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        details=details,
        ip_address=ip,
        created_at=utcnow(),
    )
    db.add(entry)
    return entry
