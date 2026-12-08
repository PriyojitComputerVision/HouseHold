"""Separate WhatsApp number per user (encrypted; NULL means the same as the phone number)

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-08
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("whatsapp", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "whatsapp")
