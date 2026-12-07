"""google_sheets_config.sheet_checkpoints: fingerprint of each sheet last written (sync only what changed)

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-07
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("google_sheets_config", sa.Column("sheet_checkpoints", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("google_sheets_config", "sheet_checkpoints")
