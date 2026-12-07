"""Family contact: encrypted phone numbers, household video room and call links

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-07
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("users", "phone", type_=sa.Text(), existing_type=sa.String(length=20), existing_nullable=True)
    op.add_column("households", sa.Column("call_room", sa.String(length=64), nullable=True))
    op.add_column("households", sa.Column("whatsapp_group_url", sa.String(length=300), nullable=True))
    op.add_column("households", sa.Column("meet_url", sa.String(length=300), nullable=True))

    # Encrypt phone numbers saved before encryption (same key and format as e-mail addresses).
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, phone FROM users WHERE phone IS NOT NULL AND phone NOT LIKE 'v1:%'")).all()
    if rows:
        from app.core.crypto import encrypt
        from app.models.user import phone_context
        from app.services.family_service import normalize_phone

        for uid, phone in rows:
            try:
                clean = normalize_phone(phone)
            except Exception:  # an old free-text value that is not a usable number
                clean = None
            bind.execute(sa.text("UPDATE users SET phone = :p WHERE id = :i"),
                         {"p": encrypt(clean, aad=phone_context(uid)) if clean else None, "i": uid})


def downgrade() -> None:
    op.drop_column("households", "meet_url")
    op.drop_column("households", "whatsapp_group_url")
    op.drop_column("households", "call_room")
    op.execute("UPDATE users SET phone = NULL")  # encrypted values do not fit the old column
    op.alter_column("users", "phone", type_=sa.String(length=20), existing_type=sa.Text(), existing_nullable=True)
