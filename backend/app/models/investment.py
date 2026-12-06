"""Investments: holdings (LIC, PPF, NPS, mutual funds, shares, bonds, FD, ...),
their cash-flows (contributions / withdrawals / income) and value snapshots.

Policy / folio / account numbers are sensitive, so they are stored encrypted
(AES-256-GCM, same key derivation as emails) and only decrypted when shown.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, Money, TimestampMixin, UTCDateTime


class InvestmentType(StrEnum):
    LIC = "LIC"                    # LIC / life-insurance endowment or money-back policy
    PPF = "PPF"                    # Public Provident Fund
    NPS = "NPS"                    # National Pension System
    MUTUAL_FUND = "MUTUAL_FUND"    # incl. SIPs
    SHARES = "SHARES"              # listed equity shares
    BONDS = "BONDS"                # govt / corporate / tax-free / SGB-style bonds
    FD = "FD"                      # fixed deposit
    RD = "RD"                      # recurring deposit
    EPF = "EPF"                    # employees' provident fund
    SSY = "SSY"                    # Sukanya Samriddhi Yojana
    GOLD = "GOLD"                  # physical / digital gold, gold ETFs
    REAL_ESTATE = "REAL_ESTATE"
    OTHER = "OTHER"


# How each type grows. FIXED = contractual/administered rate; MARKET = market-linked value.
FIXED_RATE_TYPES = {InvestmentType.PPF, InvestmentType.FD, InvestmentType.RD, InvestmentType.EPF,
                    InvestmentType.SSY, InvestmentType.BONDS, InvestmentType.LIC}
MARKET_TYPES = {InvestmentType.NPS, InvestmentType.MUTUAL_FUND, InvestmentType.SHARES, InvestmentType.GOLD,
                InvestmentType.REAL_ESTATE, InvestmentType.OTHER}

INVESTMENT_LABELS = {
    InvestmentType.LIC: ("LIC / Insurance policy", "🛡️"), InvestmentType.PPF: ("PPF", "🏛️"),
    InvestmentType.NPS: ("NPS", "👴"), InvestmentType.MUTUAL_FUND: ("Mutual fund / SIP", "📈"),
    InvestmentType.SHARES: ("Shares", "📊"), InvestmentType.BONDS: ("Bonds", "📜"),
    InvestmentType.FD: ("Fixed deposit", "🏦"), InvestmentType.RD: ("Recurring deposit", "🔁"),
    InvestmentType.EPF: ("EPF / PF", "🧾"), InvestmentType.SSY: ("Sukanya Samriddhi", "👧"),
    InvestmentType.GOLD: ("Gold", "🪙"), InvestmentType.REAL_ESTATE: ("Property", "🏠"),
    InvestmentType.OTHER: ("Other", "💼"),
}


class Compounding(StrEnum):
    MONTHLY = "MONTHLY"
    QUARTERLY = "QUARTERLY"
    HALF_YEARLY = "HALF_YEARLY"
    YEARLY = "YEARLY"


class ContributionFrequency(StrEnum):
    NONE = "NONE"
    MONTHLY = "MONTHLY"
    QUARTERLY = "QUARTERLY"
    HALF_YEARLY = "HALF_YEARLY"
    YEARLY = "YEARLY"


class TxnKind(StrEnum):
    CONTRIBUTION = "CONTRIBUTION"  # money put in (purchase, SIP, premium, deposit)
    WITHDRAWAL = "WITHDRAWAL"      # money taken out (redemption, partial withdrawal, maturity payout)
    INCOME = "INCOME"              # dividend / interest paid out to you
    FEE = "FEE"                    # charges paid


class Investment(Base, TimestampMixin):
    __tablename__ = "investments"
    __table_args__ = (
        CheckConstraint("interest_rate IS NULL OR (interest_rate >= 0 AND interest_rate <= 50)", name="rate_range"),
        CheckConstraint("contribution_amount IS NULL OR contribution_amount >= 0", name="contribution_non_negative"),
        Index("ix_investments_household_active", "household_id", "deleted_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False, index=True)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    type: Mapped[str] = mapped_column(String(20), nullable=False)
    institution: Mapped[str | None] = mapped_column(String(120))
    reference_ciphertext: Mapped[str | None] = mapped_column(Text)  # policy / folio / account no. (encrypted)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    maturity_date: Mapped[date | None] = mapped_column(Date)
    interest_rate: Mapped[Decimal | None] = mapped_column(Numeric(6, 3))  # % per year (fixed-rate types)
    compounding: Mapped[str] = mapped_column(String(12), default=Compounding.YEARLY, nullable=False)
    contribution_amount: Mapped[Decimal | None] = mapped_column(Money())  # planned SIP / premium / deposit
    contribution_frequency: Mapped[str] = mapped_column(String(12), default=ContributionFrequency.NONE, nullable=False)
    sum_assured: Mapped[Decimal | None] = mapped_column(Money())          # LIC
    expected_maturity_value: Mapped[Decimal | None] = mapped_column(Money())
    units: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    transactions: Mapped[list[InvestmentTransaction]] = relationship(
        back_populates="investment", order_by="InvestmentTransaction.txn_date", lazy="selectin",
        cascade="all, delete-orphan")
    valuations: Mapped[list[InvestmentValuation]] = relationship(
        back_populates="investment", order_by="InvestmentValuation.as_of", lazy="selectin",
        cascade="all, delete-orphan")

    @property
    def reference(self) -> str | None:
        if not self.reference_ciphertext:
            return None
        from app.core import crypto

        try:
            return crypto.decrypt(self.reference_ciphertext, aad=f"investment:{self.household_id}")
        except crypto.DecryptionError:
            return None

    @reference.setter
    def reference(self, value: str | None) -> None:
        from app.core import crypto

        value = (value or "").strip()
        self.reference_ciphertext = crypto.encrypt(value, aad=f"investment:{self.household_id}") if value else None


class InvestmentTransaction(Base, TimestampMixin):
    __tablename__ = "investment_transactions"
    __table_args__ = (CheckConstraint("amount > 0", name="amount_positive"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    investment_id: Mapped[int] = mapped_column(ForeignKey("investments.id", ondelete="CASCADE"), nullable=False, index=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False, index=True)
    txn_date: Mapped[date] = mapped_column(Date, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Money(), nullable=False)
    units: Mapped[Decimal | None] = mapped_column(Numeric(18, 4))
    notes: Mapped[str | None] = mapped_column(String(300))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    investment: Mapped[Investment] = relationship(back_populates="transactions")


class InvestmentValuation(Base, TimestampMixin):
    """Market value on a date (from a statement, app or passbook)."""

    __tablename__ = "investment_valuations"
    __table_args__ = (UniqueConstraint("investment_id", "as_of"), CheckConstraint("value >= 0", name="value_non_negative"))
    id: Mapped[int] = mapped_column(primary_key=True)
    investment_id: Mapped[int] = mapped_column(ForeignKey("investments.id", ondelete="CASCADE"), nullable=False, index=True)
    household_id: Mapped[int] = mapped_column(ForeignKey("households.id", ondelete="CASCADE"), nullable=False, index=True)
    as_of: Mapped[date] = mapped_column(Date, nullable=False)
    value: Mapped[Decimal] = mapped_column(Money(), nullable=False)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    investment: Mapped[Investment] = relationship(back_populates="valuations")
