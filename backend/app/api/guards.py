"""The single authorization entry point used by every protected endpoint.

``guard(resource, action, roles=..., perm=...)`` performs, in order:
1. Authentication  - valid JWT + active server-side session + account status.
2. RBAC            - the caller's effective role must be in ``roles`` and, if
                     given, the caller must hold permission ``perm``.
3. ABAC            - the central deny-by-default policy for (resource, action)
                     is evaluated with subject attributes (user, role, status,
                     household, permissions) and resource attributes (household,
                     target user).
Record-level ABAC (owner of an expense, target user's role, ...) is additionally
enforced inside the services once the record is loaded.

A test walks every /api/v1 route and fails if a non-public route has no guard.
"""

from __future__ import annotations

from collections.abc import Iterable

from fastapi import Depends, Request

from app.api.deps import get_active, get_auth
from app.core.errors import Forbidden
from app.models.enums import RoleCode, UserStatus
from app.services import abac_service, rbac_service
from app.services.abac_service import Resource
from app.services.rbac_service import AuthContext

MEMBER_UP = (RoleCode.MEMBER, RoleCode.ADMIN, RoleCode.SUPER_ADMIN)
ADMIN_UP = (RoleCode.ADMIN, RoleCode.SUPER_ADMIN)
SUPER = (RoleCode.SUPER_ADMIN,)
ANY_SIGNED_IN = (*MEMBER_UP, RoleCode.PENDING)


def guard(resource: str, action: str, *, roles: Iterable[str] = MEMBER_UP, perm: str | None = None,
          allow_pending: bool = False, allow_password_change: bool = False):
    roles = tuple(roles)

    async def dependency(request: Request, ctx: AuthContext = Depends(get_auth)) -> AuthContext:
        if not (allow_pending and ctx.user.status == UserStatus.PENDING) and not (
                allow_password_change and ctx.user.status == UserStatus.ACTIVE):
            ctx = await get_active(ctx)
        # --- RBAC
        if ctx.effective_role not in roles:
            raise Forbidden("Your role does not allow this action.", code="ROLE_DENIED")
        if perm:
            rbac_service.require_permission(ctx, perm)
        # --- ABAC
        target = request.path_params.get("user_pk")
        abac_service.authorize(ctx, Resource(type=resource, household_id=ctx.household_id,
                                             target_id=int(target) if target and resource in
                                             ("profile", "session", "notification") else None), action)
        request.state.guard = (resource, action)
        return ctx

    dependency.__guard__ = (resource, action, roles, perm)  # type: ignore[attr-defined]
    return Depends(dependency)
