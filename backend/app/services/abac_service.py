"""Attribute-based access control.

Every decision combines subject attributes (user id, role, status, household,
permissions) with resource attributes (type, household, owner) and the
requested action. Policies are plain functions so they are easy to test.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from app.core.errors import Forbidden, NotFound
from app.models.enums import Perm, RoleCode, UserStatus
from app.services.rbac_service import AuthContext


@dataclass(frozen=True)
class Resource:
    type: str
    household_id: int | None = None
    owner_id: int | None = None          # e.g. expense.created_by_id
    secondary_owner_id: int | None = None  # e.g. expense.paid_by_id
    target_role: str | None = None       # for user resources
    target_status: str | None = None
    target_id: int | None = None


Policy = Callable[[AuthContext, Resource], bool]


def _active(ctx: AuthContext) -> bool:
    return ctx.user.status == UserStatus.ACTIVE and not ctx.user.must_change_password


def _same_household(ctx: AuthContext, r: Resource) -> bool:
    return r.household_id is not None and r.household_id == ctx.household_id


def _expense_view(ctx, r):
    return _active(ctx) and _same_household(ctx, r)


def _expense_edit(ctx, r):
    if not _active(ctx) or not _same_household(ctx, r):
        return False
    if ctx.user.id in (r.owner_id,):
        return True
    return ctx.has(Perm.EXPENSES_MANAGE)


def _investment_edit(ctx, r):
    """Owner or creator may change an investment; investments.manage may change any."""
    if not _active(ctx) or not _same_household(ctx, r):
        return False
    if ctx.user.id in (r.owner_id, r.secondary_owner_id):
        return True
    return ctx.has(Perm.INVESTMENTS_MANAGE)


def _household_admin(ctx, r):
    """Household admins: which months count, inflation and expected-return assumptions."""
    return _active(ctx) and _same_household(ctx, r) and ctx.has(Perm.USERS_MANAGE)


def _notice_manage(ctx, r):
    """Household notices: notices.manage in that household. Notices for every
    household (household_id NULL) can only be managed by the Super Admin."""
    if not _active(ctx) or not ctx.has(Perm.NOTICES_MANAGE):
        return False
    if r.household_id is None:
        return ctx.is_super_admin
    return _same_household(ctx, r)


def _household_manage(perm: str) -> Policy:
    def policy(ctx, r):
        return _active(ctx) and _same_household(ctx, r) and ctx.has(perm)
    return policy


def _user_manage(ctx, r):
    if not _active(ctx) or not ctx.has(Perm.USERS_MANAGE):
        return False
    if r.target_id == ctx.user.id:
        return False  # use profile endpoints for self-service
    if r.target_role == RoleCode.SUPER_ADMIN:
        return False  # nobody can manage the Super Admin through admin APIs
    if ctx.is_super_admin:
        return True
    if r.target_role == RoleCode.ADMIN:
        return False  # only the Super Admin manages Admins
    # Admins manage users of their own household, plus not-yet-assigned pending registrations.
    return _same_household(ctx, r) or (r.household_id is None and r.target_status == UserStatus.PENDING)


def _user_change_role(ctx, r):
    return _user_manage(ctx, r) and ctx.is_super_admin


def _receipt_view(ctx, r):
    return _expense_view(ctx, r)


def _self_service(ctx, r):
    """Own profile/sessions/notifications: any signed-in account acting on itself
    (pending users may view their own status; never someone else's data)."""
    return ctx.user.status in (UserStatus.ACTIVE, UserStatus.PENDING) and (r.target_id in (None, ctx.user.id))


def _household_member(ctx, r):
    return _active(ctx) and _same_household(ctx, r)


def _super_admin(ctx, r):
    return _active(ctx) and ctx.is_super_admin


def _any_perm(*perms: str) -> Policy:
    def policy(ctx, r):
        return _active(ctx) and _same_household(ctx, r) and any(ctx.has(p) for p in perms)
    return policy


POLICIES: dict[tuple[str, str], Policy] = {
    # Self-service
    ("profile", "view"): _self_service,
    ("profile", "edit"): lambda c, r: _self_service(c, r) and c.user.status == UserStatus.ACTIVE,
    ("session", "manage_own"): _self_service,
    ("notification", "manage_own"): _self_service,
    # Household financial data (collection level)
    ("expense", "list"): _household_member,
    ("expense", "create"): _household_member,
    ("expense", "import"): _household_member,
    ("expense", "export"): _household_member,
    ("category", "view"): _household_member,
    ("budget", "view"): _household_member,
    ("recurring", "view"): _household_member,
    ("analytics", "view"): _household_member,
    ("history_start", "edit"): _household_admin,
    ("family", "view"): _household_member,
    ("family", "call"): _household_member,
    ("family_links", "edit"): _household_admin,
    ("finance_assumptions", "view"): _household_admin,
    ("finance_assumptions", "edit"): _household_admin,
    ("prediction", "view"): _household_member,
    ("recommendation", "view"): _household_member,
    ("recommendation", "generate"): _household_member,
    ("report", "own"): _household_member,
    ("member", "list"): _household_member,
    # Household financial data (record level)
    ("expense", "view"): _expense_view,
    ("expense", "edit"): _expense_edit,
    ("expense", "delete"): _expense_edit,
    ("receipt", "view"): _receipt_view,
    ("receipt", "upload"): _expense_edit,
    ("receipt", "delete"): _expense_edit,
    ("notice", "view"): _household_member,
    ("birthday", "list"): _household_member,
    ("notice", "manage"): _notice_manage,
    ("investment", "list"): _household_member,
    ("investment", "create"): _household_member,
    ("investment", "view"): _expense_view,
    ("investment", "edit"): _investment_edit,
    ("investment", "delete"): _investment_edit,
    # Administration
    ("category", "manage"): _household_manage(Perm.CATEGORIES_MANAGE),
    ("budget", "manage"): _household_manage(Perm.BUDGETS_MANAGE),
    ("recurring", "manage"): _household_manage(Perm.EXPENSES_MANAGE),
    ("report", "household"): _household_manage(Perm.REPORTS_MANAGE),
    ("user", "list"): _any_perm(Perm.USERS_MANAGE),
    ("user", "create"): _any_perm(Perm.USERS_MANAGE),
    ("user", "manage"): _user_manage,
    ("user", "delete"): _user_manage,  # Super Admin: anyone but self/Super Admin; Admin: members of own household
    ("user", "change_role"): _user_change_role,
    ("permission", "manage"): _super_admin,
    ("household", "manage"): _super_admin,
    ("audit", "view"): _household_manage(Perm.AUDIT_VIEW),
    ("session", "manage_others"): _any_perm(Perm.USERS_MANAGE),
    ("ml", "train"): _household_manage(Perm.ML_TRAIN),
    ("ml", "publish"): _household_manage(Perm.ML_PUBLISH),
    ("ml", "view_admin"): _any_perm(Perm.ML_TRAIN, Perm.ML_PUBLISH),
    ("ml", "settings"): lambda c, r: _super_admin(c, r) and _same_household(c, r),
    ("sheets", "manage"): _household_manage(Perm.SHEETS_MANAGE),
}


def is_allowed(ctx: AuthContext, resource: Resource, action: str) -> bool:
    policy = POLICIES.get((resource.type, action))
    if policy is None:
        return False  # deny by default
    return bool(policy(ctx, resource))


def authorize(ctx: AuthContext, resource: Resource, action: str, *, hide: bool = False) -> None:
    """Raise if not allowed. ``hide=True`` returns 404 for cross-household access so
    that the existence of other households' records is not revealed."""
    if is_allowed(ctx, resource, action):
        return
    if hide and resource.household_id is not None and resource.household_id != ctx.household_id:
        raise NotFound(f"{resource.type.capitalize()} not found.")
    raise Forbidden("You are not allowed to perform this action.", code="ACCESS_DENIED")
