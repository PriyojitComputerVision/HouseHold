from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, JSONText, TimestampMixin, UTCDateTime


def phone_context(user_id: int) -> str:
    """Encryption context binding a phone ciphertext to its owner: copied onto another user it won't decrypt.
    (Not a secret; the key comes from EMAIL_ENCRYPTION_KEY.)"""
    return f"user:{user_id}:phone"


def whatsapp_context(user_id: int) -> str:
    """Encryption context for a separate WhatsApp number (bound to its owner, like the phone number)."""
    return f"user:{user_id}:whatsapp"


class Household(Base, TimestampMixin):
    __tablename__ = "households"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="INR", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Family contact: private video room (created automatically) and links admins paste once.
    call_room: Mapped[str | None] = mapped_column(String(64), nullable=True)
    whatsapp_group_url: Mapped[str | None] = mapped_column(String(300), nullable=True)
    meet_url: Mapped[str | None] = mapped_column(String(300), nullable=True)


class User(Base, TimestampMixin):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)  # login id
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    # Phone number, encrypted at rest (AES-256-GCM) like e-mails; use the ``phone`` property.
    phone_encrypted: Mapped[str | None] = mapped_column("phone", Text, nullable=True)
    # WhatsApp number only when it differs from the phone number (NULL = same as phone), encrypted the same way.
    whatsapp_encrypted: Mapped[str | None] = mapped_column("whatsapp", Text, nullable=True)
    date_of_birth: Mapped[date | None] = mapped_column(Date, nullable=True)  # required for new accounts
    relationship_label: Mapped[str | None] = mapped_column(String(40), nullable=True)  # e.g. "Father", set by admins
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    google_sub: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="PENDING", nullable=False, index=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    password_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    approved_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    auth_provider: Mapped[str] = mapped_column(String(16), default="password", nullable=False)

    membership: Mapped[HouseholdMember | None] = relationship(
        back_populates="user", uselist=False, foreign_keys="HouseholdMember.user_id", lazy="joined")
    role_link: Mapped[UserRole | None] = relationship(
        back_populates="user", uselist=False, foreign_keys="UserRole.user_id", lazy="joined")
    emails: Mapped[list[UserEmail]] = relationship(
        back_populates="user", foreign_keys="UserEmail.user_id", lazy="selectin",
        order_by="(UserEmail.is_primary.desc(), UserEmail.id)", cascade="all, delete-orphan")

    @property
    def phone(self) -> str | None:
        from app.core.crypto import decrypt

        return decrypt(self.phone_encrypted, aad=phone_context(self.id)) if self.phone_encrypted else None

    @phone.setter
    def phone(self, value: str | None) -> None:
        from app.core.crypto import encrypt

        if value and self.id is None:
            raise ValueError("Save the user before setting a phone number (it is bound to the user id).")
        self.phone_encrypted = encrypt(value, aad=phone_context(self.id)) if value else None

    @property
    def whatsapp_number(self) -> str | None:
        """The separate WhatsApp number, or None when WhatsApp uses the phone number."""
        from app.core.crypto import decrypt

        return decrypt(self.whatsapp_encrypted, aad=whatsapp_context(self.id)) if self.whatsapp_encrypted else None

    @whatsapp_number.setter
    def whatsapp_number(self, value: str | None) -> None:
        from app.core.crypto import encrypt

        if value and self.id is None:
            raise ValueError("Save the user before setting a WhatsApp number (it is bound to the user id).")
        self.whatsapp_encrypted = encrypt(value, aad=whatsapp_context(self.id)) if value else None

    @property
    def whatsapp_same_as_phone(self) -> bool:
        return self.whatsapp_encrypted is None

    @property
    def whatsapp(self) -> str | None:
        """The number to use for WhatsApp: the separate one if set, otherwise the phone number."""
        return self.whatsapp_number or self.phone

    @property
    def email(self) -> str | None:
        """Primary email (accounts can have several attached emails)."""
        for e in self.emails:
            if e.is_primary:
                return e.email
        return self.emails[0].email if self.emails else None

    @property
    def household_id(self) -> int | None:
        return self.membership.household_id if self.membership else None

    @property
    def role(self) -> str:
        return self.role_link.role.code if self.role_link else "MEMBER"


class UserEmail(Base):
    """An email attached to an account. Users may have several (e.g. a new address
    after losing access to the old one); any attached email can be used to sign in."""

    __tablename__ = "user_emails"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    # The address is stored ONLY encrypted (AES-256-GCM). email_hash is a keyed HMAC
    # blind index used for exact-match lookups and uniqueness.
    email_ciphertext: Mapped[str] = mapped_column(Text, nullable=False)
    email_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)  # verified by Google sign-in
    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    user: Mapped[User] = relationship(back_populates="emails", foreign_keys=[user_id])

    @property
    def email(self) -> str:
        """Decrypted on access only."""
        from app.core import crypto

        return crypto.decrypt(self.email_ciphertext)

    @email.setter
    def email(self, value: str) -> None:
        from app.core import crypto

        normalized = crypto.normalize_email(value)
        self.email_ciphertext = crypto.encrypt(normalized)
        self.email_hash = crypto.blind_index(normalized)


class HouseholdMember(Base):
    __tablename__ = "household_members"
    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True)
    joined_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    user: Mapped[User] = relationship(back_populates="membership", foreign_keys=[user_id])
    household: Mapped[Household] = relationship(lazy="joined")


class Role(Base):
    __tablename__ = "roles"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    description: Mapped[str] = mapped_column(String(200), default="", nullable=False)


class Permission(Base):
    __tablename__ = "permissions"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True, nullable=False)
    description: Mapped[str] = mapped_column(String(200), default="", nullable=False)


class UserRole(Base):
    """Each user has exactly one assigned role (enforced by the unique user_id)."""

    __tablename__ = "user_roles"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), nullable=False)
    assigned_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    assigned_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    user: Mapped[User] = relationship(back_populates="role_link", foreign_keys=[user_id])
    role: Mapped[Role] = relationship(lazy="joined")


class RolePermission(Base):
    __tablename__ = "role_permissions"
    __table_args__ = (UniqueConstraint("role_id", "permission_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id", ondelete="CASCADE"), nullable=False)
    permission_id: Mapped[int] = mapped_column(ForeignKey("permissions.id", ondelete="CASCADE"), nullable=False)


class UserPermission(Base):
    """Per-user override: granted=True adds a permission, granted=False revokes a role default."""

    __tablename__ = "user_permissions"
    __table_args__ = (UniqueConstraint("user_id", "permission_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    permission_id: Mapped[int] = mapped_column(ForeignKey("permissions.id", ondelete="CASCADE"), nullable=False)
    granted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    granted_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    permission: Mapped[Permission] = relationship(lazy="joined")


class UserSession(Base):
    """Server-side session; one row per signed-in browser profile."""

    __tablename__ = "user_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)  # uuid4 hex
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    refresh_token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    previous_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    remember_me: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    auth_method: Mapped[str] = mapped_column(String(16), default="password", nullable=False)
    user_agent: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    ip_address: Mapped[str] = mapped_column(String(64), default="", nullable=False)  # informational only
    device_label: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    last_used_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(60), nullable=True)
    rotation_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    __table_args__ = (Index("ix_login_attempts_identifier_at", "identifier", "attempted_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    identifier: Mapped[str] = mapped_column(String(254), nullable=False)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    ip_address: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reason: Mapped[str] = mapped_column(String(60), default="", nullable=False)
    attempted_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)


class PasswordReset(Base):
    """Admin-assisted password reset: user requests, an admin issues a one-time code."""

    __tablename__ = "password_resets"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), default="REQUESTED", nullable=False)  # REQUESTED/ISSUED/USED/EXPIRED
    code_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False)
    issued_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    issued_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    extra: Mapped[dict | None] = mapped_column(JSONText, nullable=True)
