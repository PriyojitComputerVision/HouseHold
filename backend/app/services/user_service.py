"""User administration: approval workflow, admin-created accounts, roles, status,
temporary passwords, reset codes and multi-email profiles."""

from __future__ import annotations

import logging
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto, security
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.timeutils import utcnow
from app.models import Expense, Household, PasswordReset, User, UserEmail
from app.models.enums import RoleCode, UserStatus
from app.repositories import user_repository as users
from app.services import abac_service, audit_service, notification_service, session_service
from app.services.abac_service import Resource
from app.services.auth_service import (
    hash_password,
    validate_date_of_birth,
    validate_full_name,
    validate_new_password,
    validate_user_id,
)
from app.services.bootstrap_service import assign_household, assign_role
from app.services.rbac_service import AuthContext

log = logging.getLogger("app.users")

ASSIGNABLE_ROLES = {RoleCode.ADMIN, RoleCode.MEMBER}


def user_resource(target: User) -> Resource:
    return Resource(type="user", household_id=target.household_id, target_role=target.role,
                    target_status=target.status, target_id=target.id)


async def get_managed_user(db: AsyncSession, ctx: AuthContext, user_pk: int, action: str = "manage") -> User:
    target = await users.get(db, user_pk)
    if target is None:
        raise NotFound("User not found.")
    abac_service.authorize(ctx, user_resource(target), action, hide=True)
    return target


async def list_users(db: AsyncSession, ctx: AuthContext, status: str | None = None) -> list[User]:
    stmt = select(User).order_by(func.lower(User.full_name))
    if status:
        stmt = stmt.where(User.status == status)
    rows = (await db.scalars(stmt)).unique()
    if ctx.is_super_admin:
        return list(rows)
    return [u for u in rows if u.household_id == ctx.household_id
            or (u.household_id is None and u.status == UserStatus.PENDING)]


async def _target_household(db: AsyncSession, ctx: AuthContext, household_id: int | None) -> int:
    hid = household_id or ctx.household_id
    if hid is None:
        raise ValidationFailed("Please choose a household.")
    if hid != ctx.household_id and not ctx.is_super_admin:
        raise Forbidden("You can only add users to your own household.")
    if await db.get(Household, hid) is None:
        raise ValidationFailed("Household not found.")
    return hid


async def approve(db: AsyncSession, ctx: AuthContext, user_pk: int, household_id: int | None, ip: str) -> User:
    target = await get_managed_user(db, ctx, user_pk)
    if target.status not in (UserStatus.PENDING, UserStatus.REJECTED):
        raise Conflict("Only pending or rejected registrations can be approved.")
    hid = await _target_household(db, ctx, household_id)
    target.status = UserStatus.ACTIVE
    target.approved_by_id = ctx.user.id
    target.approved_at = utcnow()
    await assign_household(db, target, hid)
    await assign_role(db, target, RoleCode.MEMBER, ctx.user)
    await notification_service.notify(db, target.id, "account.approved", "Your account has been approved",
                                      "Welcome! You can now use the household expense tracker.", household_id=hid)
    audit_service.log(db, "user.approve", actor=ctx.user, household_id=hid, entity_type="user", entity_id=target.id, ip=ip)
    await db.commit()
    return target


async def reject(db: AsyncSession, ctx: AuthContext, user_pk: int, reason: str | None, ip: str) -> User:
    target = await get_managed_user(db, ctx, user_pk)
    if target.status != UserStatus.PENDING:
        raise Conflict("Only pending registrations can be rejected.")
    target.status = UserStatus.REJECTED
    await session_service.revoke_all(db, target.id, "rejected")
    audit_service.log(db, "user.reject", actor=ctx.user, entity_type="user", entity_id=target.id,
                      details={"reason": reason}, ip=ip)
    await db.commit()
    return target


async def create_user(db: AsyncSession, ctx: AuthContext, *, user_id: str, full_name: str, email: str | None,
                      temporary_password: str | None, role: str, status: str, household_id: int | None,
                      date_of_birth: date, ip: str, relationship: str | None = None) -> tuple[User, str]:
    if not ctx.has("users.manage"):
        raise Forbidden("You do not have permission to create users.")
    uid = validate_user_id(user_id)
    name = validate_full_name(full_name)
    dob = validate_date_of_birth(date_of_birth)
    if role not in ASSIGNABLE_ROLES:
        raise ValidationFailed("Role must be ADMIN or MEMBER.")
    if role == RoleCode.ADMIN and not ctx.is_super_admin:
        raise Forbidden("Only the Super Admin can create Admin accounts.")
    if status not in (UserStatus.ACTIVE, UserStatus.PENDING, UserStatus.DISABLED):
        raise ValidationFailed("Invalid account status.")
    if await users.by_login_id(db, uid):
        raise Conflict("This User ID is already taken.", code="USER_ID_TAKEN", details=[{"field": "user_id"}])
    email_n = None
    if email:
        email_n = users.normalize_email(email)
        if await users.email_owner(db, email_n):
            raise Conflict("This email address is already registered.", code="EMAIL_TAKEN")
    hid = await _target_household(db, ctx, household_id)
    password = temporary_password or security.generate_temporary_password()
    validate_new_password(password, None, uid)
    user = User(user_id=uid, full_name=name, password_hash=await hash_password(password), status=status,
                date_of_birth=dob, relationship_label=clean_relationship(relationship),
                must_change_password=True, auth_provider="admin", approved_by_id=ctx.user.id, approved_at=utcnow())
    db.add(user)
    await db.flush()
    if email_n:
        db.add(UserEmail(user_id=user.id, email=email_n, is_primary=True, added_by_id=ctx.user.id, added_at=utcnow()))
    await assign_role(db, user, role, ctx.user)
    await assign_household(db, user, hid)
    audit_service.log(db, "user.create", actor=ctx.user, household_id=hid, entity_type="user", entity_id=user.id,
                      details={"user_id": uid, "role": role, "status": status}, ip=ip)
    await db.commit()
    return user, password


RELATIONSHIPS = ("Father", "Mother", "Wife", "Son", "Daughter")


def clean_relationship(value: str | None) -> str | None:
    """Optional family relationship: one of RELATIONSHIPS (an empty value clears it)."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    match = next((r for r in RELATIONSHIPS if r.lower() == value.lower()), None)
    if match is None:
        raise ValidationFailed(f"Relationship must be one of: {', '.join(RELATIONSHIPS)}.",
                               details=[{"field": "relationship"}])
    return match


async def update_profile(db: AsyncSession, ctx: AuthContext, target: User, *, full_name: str | None = None,
                         phone: str | None = None, whatsapp: str | None = None,
                         whatsapp_same_as_phone: bool | None = None, date_of_birth: date | None = None,
                         relationship: str | None = None, ip: str = "") -> User:
    from app.services.family_service import normalize_phone

    if full_name is not None:
        target.full_name = validate_full_name(full_name)
    if phone is not None:
        target.phone = normalize_phone(phone)  # "" clears it; 10-digit Indian numbers get +91
    if whatsapp_same_as_phone:
        target.whatsapp_number = None  # WhatsApp uses the phone number
    elif whatsapp is not None or whatsapp_same_as_phone is False:
        number = normalize_phone(whatsapp, field="whatsapp") if whatsapp is not None else target.whatsapp_number
        if number is None and whatsapp_same_as_phone is False:
            raise ValidationFailed("Please enter the WhatsApp number, or choose 'Same as mobile number'.",
                                   details=[{"field": "whatsapp"}])
        target.whatsapp_number = None if number == target.phone else number  # identical = same as phone
    if date_of_birth is not None:
        target.date_of_birth = validate_date_of_birth(date_of_birth)
    if relationship is not None:  # set by admins only (the /auth/me route never passes it); "" clears it
        target.relationship_label = clean_relationship(relationship)
    audit_service.log(db, "user.profile_update", actor=ctx.user, entity_type="user", entity_id=target.id, ip=ip)
    await db.commit()
    return target


async def set_status(db: AsyncSession, ctx: AuthContext, user_pk: int, status: str, ip: str) -> User:
    target = await get_managed_user(db, ctx, user_pk)
    if status not in (UserStatus.ACTIVE, UserStatus.DISABLED):
        raise ValidationFailed("Status must be ACTIVE or DISABLED.")
    if status == UserStatus.ACTIVE and target.household_id is None:
        raise ValidationFailed("Approve the user into a household first.")
    target.status = status
    if status == UserStatus.DISABLED:
        # Access is lost immediately: every request re-checks status and sessions are revoked.
        await session_service.revoke_all(db, target.id, "disabled")
    audit_service.log(db, f"user.{'disable' if status == UserStatus.DISABLED else 'enable'}", actor=ctx.user,
                      entity_type="user", entity_id=target.id, ip=ip)
    await db.commit()
    return target


async def change_role(db: AsyncSession, ctx: AuthContext, user_pk: int, role: str, ip: str) -> User:
    target = await get_managed_user(db, ctx, user_pk, action="change_role")
    if role not in ASSIGNABLE_ROLES:
        raise ValidationFailed("Role must be ADMIN or MEMBER. The Super Admin role cannot be assigned here.")
    if target.status != UserStatus.ACTIVE:
        raise ValidationFailed("Only active users can be promoted or demoted.")
    old = target.role
    await assign_role(db, target, role, ctx.user)
    audit_service.log(db, "user.role_change", actor=ctx.user, entity_type="user", entity_id=target.id,
                      details={"from": old, "to": role}, ip=ip)
    await db.commit()
    return target


async def move_household(db: AsyncSession, ctx: AuthContext, user_pk: int, household_id: int, ip: str) -> User:
    if not ctx.is_super_admin:
        raise Forbidden("Only the Super Admin can move users between households.")
    target = await get_managed_user(db, ctx, user_pk)
    if await db.get(Household, household_id) is None:
        raise NotFound("Household not found.")
    await assign_household(db, target, household_id)
    audit_service.log(db, "user.household_change", actor=ctx.user, entity_type="user", entity_id=target.id,
                      details={"household_id": household_id}, ip=ip)
    await db.commit()
    return target


async def set_temporary_password(db: AsyncSession, ctx: AuthContext, user_pk: int, password: str | None,
                                 ip: str) -> tuple[User, str]:
    target = await get_managed_user(db, ctx, user_pk)
    pwd = password or security.generate_temporary_password()
    validate_new_password(pwd, None, target.user_id)
    target.password_hash = await hash_password(pwd)
    target.must_change_password = True
    target.failed_login_count = 0
    target.locked_until = None
    await session_service.revoke_all(db, target.id, "temporary_password_issued")
    for req in await db.scalars(select(PasswordReset).where(PasswordReset.user_id == target.id,
                                                            PasswordReset.status.in_(["REQUESTED", "ISSUED"]))):
        req.status = "USED"
        req.used_at = utcnow()
        req.note = "Resolved with a temporary password"
    audit_service.log(db, "user.temporary_password", actor=ctx.user, entity_type="user", entity_id=target.id, ip=ip)
    await db.commit()
    return target, pwd


async def issue_reset_code(db: AsyncSession, ctx: AuthContext, user_pk: int, ip: str) -> tuple[User, str, object]:
    target = await get_managed_user(db, ctx, user_pk)
    code = "-".join(security.new_token(6)[:4].upper() for _ in range(3))
    req = await db.scalar(select(PasswordReset).where(PasswordReset.user_id == target.id,
                                                      PasswordReset.status == "REQUESTED"))
    for old in await db.scalars(select(PasswordReset).where(PasswordReset.user_id == target.id,
                                                            PasswordReset.status == "ISSUED")):
        old.status = "EXPIRED"
    if req is None:
        req = PasswordReset(user_id=target.id, requested_at=utcnow())
        db.add(req)
    req.status = "ISSUED"
    req.code_hash = security.hash_token(code)
    req.issued_by_id = ctx.user.id
    req.issued_at = utcnow()
    req.expires_at = utcnow() + timedelta(hours=24)
    audit_service.log(db, "user.reset_code_issued", actor=ctx.user, entity_type="user", entity_id=target.id, ip=ip)
    await db.commit()
    return target, code, req.expires_at


async def pending_resets(db: AsyncSession, ctx: AuthContext) -> list[tuple[PasswordReset, User]]:
    rows = await db.execute(select(PasswordReset, User).join(User, User.id == PasswordReset.user_id)
                            .where(PasswordReset.status.in_(["REQUESTED", "ISSUED"]))
                            .order_by(PasswordReset.requested_at.desc()))
    out = []
    for req, user in rows.unique():
        if abac_service.is_allowed(ctx, user_resource(user), "manage"):
            out.append((req, user))
    return out


# ------------------------------------------------------------------ multiple emails per account
async def add_email(db: AsyncSession, ctx: AuthContext, user_pk: int, email: str, *, make_primary: bool,
                    merge_pending_duplicate: bool, ip: str) -> User:
    """Attach another email to an account (e.g. the user lost access to the old one).

    If the email belongs to a duplicate *pending* registration (the person signed up again
    with the new address), ``merge_pending_duplicate`` closes that registration and moves the
    email to this account. Accounts with any expense history are never merged automatically.
    """
    target = await get_managed_user(db, ctx, user_pk)
    email_n = users.normalize_email(email)
    if "@" not in email_n or len(email_n) > 254:
        raise ValidationFailed("Please enter a valid email address.")
    owner = await users.email_owner(db, email_n)
    if owner is not None:
        if owner.user_id == target.id:
            raise Conflict("This email is already attached to this account.")
        dup = await users.get(db, owner.user_id)
        if dup.status != UserStatus.PENDING or dup.role == RoleCode.SUPER_ADMIN:
            raise Conflict("This email belongs to another active account.", code="EMAIL_TAKEN")
        has_history = await db.scalar(select(func.count(Expense.id)).where(Expense.created_by_id == dup.id)) or 0
        if has_history:
            raise Conflict("The other account has expense history and cannot be merged automatically.")
        if not merge_pending_duplicate:
            raise Conflict(f"This email belongs to a pending registration ({dup.full_name}, {dup.user_id}). "
                           "Confirm merging to close that registration and attach the email here.",
                           code="EMAIL_ON_PENDING_DUPLICATE",
                           details={"duplicate_user_pk": dup.id, "duplicate_user_id": dup.user_id})
        if dup.google_sub and not target.google_sub:
            target.google_sub, dup.google_sub = dup.google_sub, None
        await db.delete(owner)
        await db.flush()
        dup.status = UserStatus.REJECTED
        await session_service.revoke_all(db, dup.id, "merged_into_other_account")
        audit_service.log(db, "user.duplicate_merged", actor=ctx.user, entity_type="user", entity_id=dup.id,
                          details={"merged_into": target.id, "email": crypto.mask_email(email_n)}, ip=ip)
    if make_primary or not target.emails:
        for e in target.emails:
            e.is_primary = False
    db.add(UserEmail(user_id=target.id, email=email_n, is_primary=make_primary or not target.emails,
                     verified=False, added_by_id=ctx.user.id, added_at=utcnow()))
    await db.flush()
    await users.reload(db, target)
    audit_service.log(db, "user.email_added", actor=ctx.user, entity_type="user", entity_id=target.id,
                      details={"email": crypto.mask_email(email_n), "primary": make_primary}, ip=ip)
    await db.commit()
    return target


async def set_primary_email(db: AsyncSession, actor: User, target: User, email_id: int, ip: str) -> User:
    found = next((e for e in target.emails if e.id == email_id), None)
    if found is None:
        raise NotFound("Email not found on this account.")
    for e in target.emails:
        e.is_primary = e.id == email_id
    audit_service.log(db, "user.email_primary", actor=actor, entity_type="user", entity_id=target.id,
                      details={"email": crypto.mask_email(found.email)}, ip=ip)
    await db.commit()
    await users.reload(db, target)
    return target


async def remove_email(db: AsyncSession, ctx: AuthContext, user_pk: int, email_id: int, ip: str) -> User:
    target = await get_managed_user(db, ctx, user_pk)
    found = next((e for e in target.emails if e.id == email_id), None)
    if found is None:
        raise NotFound("Email not found on this account.")
    if len(target.emails) == 1 and not target.password_hash:
        raise ValidationFailed("Cannot remove the only email of an account without a password.")
    was_primary = found.is_primary
    masked = crypto.mask_email(found.email)
    await db.delete(found)
    await db.flush()
    await users.reload(db, target)
    if was_primary and target.emails:
        target.emails[0].is_primary = True
    audit_service.log(db, "user.email_removed", actor=ctx.user, entity_type="user", entity_id=target.id,
                      details={"email": masked}, ip=ip)
    await db.commit()
    await users.reload(db, target)
    return target


async def delete_user(db: AsyncSession, ctx: AuthContext, user_pk: int, *, confirm_user_id: str,
                      delete_records: bool, ip: str) -> dict:
    """Permanently delete an account (admin only, never yourself or the Super Admin).

    delete_records=False keeps the household's history: their expenses/investments stay and
    show as "unassigned". delete_records=True also permanently removes every expense (with
    receipt files), recurring rule and investment they created or own.
    """
    from app.core.storage import storage
    from app.integrations.google_sheets import queue as sheets_queue
    from app.models import Investment, Receipt, RecurringExpense
    from app.models.enums import SyncOp

    target = await get_managed_user(db, ctx, user_pk, action="delete")
    if (confirm_user_id or "").strip().lower() != target.user_id.lower():
        raise ValidationFailed("Type the person's User ID exactly to confirm the deletion.", code="CONFIRMATION_MISMATCH")
    household_id = target.household_id
    counts = {"expenses": 0, "receipts": 0, "recurring": 0, "investments": 0}
    receipt_keys: list[str] = []
    if delete_records:
        exp_ids = list(await db.scalars(select(Expense.id).where(Expense.created_by_id == target.id)))
        if exp_ids:
            receipts = list(await db.scalars(select(Receipt).where(Receipt.expense_id.in_(exp_ids))))
            receipt_keys = [r.stored_filename for r in receipts]
            counts["receipts"] = len(receipts)
            for r in receipts:
                await db.delete(r)
            for e in await db.scalars(select(Expense).where(Expense.id.in_(exp_ids))):
                await db.delete(e)
            counts["expenses"] = len(exp_ids)
        for r in await db.scalars(select(RecurringExpense).where(RecurringExpense.created_by_id == target.id)):
            await db.delete(r)
            counts["recurring"] += 1
        for inv in await db.scalars(select(Investment).where(
                (Investment.owner_id == target.id) | (Investment.created_by_id == target.id))):
            await db.delete(inv)
            counts["investments"] += 1
    await session_service.revoke_all(db, target.id, "account_deleted")
    audit_service.log(db, "user.delete", actor=ctx.user, household_id=household_id, entity_type="user",
                      entity_id=target.id, ip=ip,
                      details={"user_id": target.user_id, "email": crypto.mask_email(target.email),
                               "records_deleted": delete_records, **counts})
    # Delete with SQL so the database's ON DELETE CASCADE / SET NULL rules apply
    # (emails, sessions, roles, membership go; kept records become "unassigned").
    from sqlalchemy import delete as sql_delete
    target_id, target_user_id = target.id, target.user_id
    await db.flush()
    db.expunge(target)
    await db.execute(sql_delete(User).where(User.id == target_id))
    if delete_records and counts["expenses"] and household_id:
        await sheets_queue.enqueue(db, household_id, SyncOp.FULL_RESYNC, requested_by_id=ctx.user.id, force=True)
    await db.commit()
    # Remove receipt files only after the database commit succeeded.
    from app.services.receipt_service import _key as receipt_key
    for name in receipt_keys:
        try:
            await storage().delete(receipt_key(household_id, name))
        except Exception:  # noqa: BLE001 - best effort; orphaned files are harmless and private
            log.warning("Could not delete a receipt file of a deleted user")
    return {"deleted_user": target_user_id, "records_deleted": delete_records, **counts}
