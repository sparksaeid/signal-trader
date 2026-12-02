"""Subscription plans, a user's access periods, and manual payments.

Billing is explicit data, not a boolean on the user. A boolean cannot answer
"when did it end", "who granted it", or "which payment paid for it", and those
are exactly the questions an operator and a customer ask when access stops.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Timestamp, Usd, enum_column
from src.domain.enums import (
    PaymentMethod,
    SubscriptionSource,
    SubscriptionStatus,
)


class SubscriptionPlan(Base, IdMixin, TimestampMixin):
    """A purchasable access period and its limits."""

    __tablename__ = "subscription_plan"
    __table_args__ = (
        UniqueConstraint("code", name="uq_subscription_plan_code"),
        CheckConstraint("duration_days > 0", name="duration_positive"),
        CheckConstraint("price_usd >= 0", name="price_non_negative"),
        CheckConstraint("max_accounts > 0", name="max_accounts_positive"),
        CheckConstraint("max_channels > 0", name="max_channels_positive"),
    )

    code: Mapped[str] = mapped_column(String(32), nullable=False)
    name_fa: Mapped[str] = mapped_column(String(120), nullable=False)
    name_en: Mapped[str] = mapped_column(String(120), nullable=False)
    duration_days: Mapped[int] = mapped_column(Integer, nullable=False)
    price_usd: Mapped[Decimal] = mapped_column(
        Usd, nullable=False, default=Decimal("0"), server_default=text("0")
    )
    max_accounts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    max_channels: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default=text("3")
    )
    is_trial: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )


class Subscription(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """One access period for one user.

    Historical rows remain after they end. The effective status is computed from
    the row and the clock; the reaper writes the terminal status back so a report
    does not have to guess.
    """

    __tablename__ = "subscription"
    __table_args__ = (
        Index("ix_subscription_owner_period", "owner_id", "period_end"),
        # At most one live row per user. A second grant extends the existing row
        # rather than creating a competing period.
        Index(
            "uq_subscription_one_live_per_owner",
            "owner_id",
            unique=True,
            postgresql_where=text("status IN ('trialing', 'active')"),
        ),
        CheckConstraint("period_end > period_start", name="period_ordered"),
    )

    plan_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("subscription_plan.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[SubscriptionStatus] = mapped_column(
        enum_column(SubscriptionStatus, name="subscription_status"),
        nullable=False,
        default=SubscriptionStatus.ACTIVE,
        server_default=SubscriptionStatus.ACTIVE.value,
    )
    period_start: Mapped[dt.datetime] = mapped_column(Timestamp, nullable=False)
    period_end: Mapped[dt.datetime] = mapped_column(Timestamp, nullable=False)
    source: Mapped[SubscriptionSource] = mapped_column(
        enum_column(SubscriptionSource, name="subscription_source"),
        nullable=False,
        default=SubscriptionSource.ADMIN,
        server_default=SubscriptionSource.ADMIN.value,
    )
    note: Mapped[str | None] = mapped_column(Text)
    #: The admin or system actor that created or last changed the period.
    created_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("owner.id", ondelete="SET NULL")
    )
    canceled_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)


class Payment(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """A manual payment record. Never proof of access on its own."""

    __tablename__ = "payment"
    __table_args__ = (
        CheckConstraint("amount >= 0", name="amount_non_negative"),
        Index("ix_payment_owner_received", "owner_id", "received_at"),
    )

    subscription_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("subscription.id", ondelete="SET NULL")
    )
    amount: Mapped[Decimal] = mapped_column(Usd, nullable=False)
    currency: Mapped[str] = mapped_column(
        String(12), nullable=False, default="USD", server_default="USD"
    )
    method: Mapped[PaymentMethod] = mapped_column(
        enum_column(PaymentMethod, name="payment_method"),
        nullable=False,
        default=PaymentMethod.MANUAL,
        server_default=PaymentMethod.MANUAL.value,
    )
    reference: Mapped[str | None] = mapped_column(String(200))
    received_at: Mapped[dt.datetime] = mapped_column(
        Timestamp, nullable=False, server_default=text("now()")
    )
    recorded_by: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("owner.id", ondelete="SET NULL")
    )
    note: Mapped[str | None] = mapped_column(Text)
