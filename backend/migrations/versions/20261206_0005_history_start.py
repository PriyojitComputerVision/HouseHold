"""Admin settings: history start month, inflation and expected returns; recurring amount history

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-06
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("ml_settings", sa.Column("history_start", sa.Date(), nullable=True))
    op.add_column("ml_settings", sa.Column("ignored_months", JSONB(), nullable=True))
    op.add_column("ml_settings", sa.Column("inflation_pct", sa.Numeric(5, 2), nullable=True))
    op.add_column("ml_settings", sa.Column("return_rates", JSONB(), nullable=True))
    op.add_column("recurring_expenses", sa.Column("amount_history", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("recurring_expenses", "amount_history")
    op.drop_column("ml_settings", "return_rates")
    op.drop_column("ml_settings", "inflation_pct")
    op.drop_column("ml_settings", "ignored_months")
    op.drop_column("ml_settings", "history_start")
