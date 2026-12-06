"""Role-based checks on an authenticated context."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.core.errors import Forbidden
from app.models import User, UserSession
from app.models.enums import RoleCode, UserStatus


@dataclass
class AuthContext:
    user: User
    session: UserSession | None
    permissions: set[str] = field(default_factory=set)

    @property
    def role(self) -> str:
        return self.user.role

    @property
    def effective_role(self) -> str:
        """SUPER_ADMIN/ADMIN/MEMBER when active, otherwise the status (PENDING/REJECTED/DISABLED)."""
        if self.user.status != UserStatus.ACTIVE:
            return self.user.status
        return self.user.role

    @property
    def household_id(self) -> int | None:
        return self.user.household_id

    @property
    def is_super_admin(self) -> bool:
        return self.user.role == RoleCode.SUPER_ADMIN and self.user.status == UserStatus.ACTIVE

    @property
    def is_admin(self) -> bool:
        return self.user.status == UserStatus.ACTIVE and self.user.role in (RoleCode.ADMIN, RoleCode.SUPER_ADMIN)

    def has(self, perm: str) -> bool:
        return self.is_super_admin or perm in self.permissions


def require_role(ctx: AuthContext, *roles: str) -> None:
    if ctx.effective_role not in roles:
        raise Forbidden("You do not have access to this feature.")


def require_permission(ctx: AuthContext, perm: str) -> None:
    if not ctx.has(perm):
        raise Forbidden("You do not have permission to perform this action.", code="PERMISSION_DENIED",
                        details={"permission": perm})
