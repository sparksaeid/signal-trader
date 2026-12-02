"""Exchange orders and fills.

Two constraints carry most of the weight:

* ``uq_exchange_order_exchange_account_id_client_order_id`` -- the client order
  id is generated and committed *before* the request leaves the process. A
  retry, a reconnect or a restart therefore cannot produce a second order, and
  an ambiguous timeout can be resolved by asking the venue about a id we already
  know.
* ``uq_fill_exchange_account_id_exchange_trade_id`` -- fills arrive over both the
  WebSocket and REST reconciliation, frequently twice. Ingestion is
  ``INSERT ... ON CONFLICT DO NOTHING``, so double delivery is a no-op by
  construction rather than by remembering to deduplicate.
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
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Amount, ExternalId, Symbol, Timestamp, Usd, enum_column
from src.domain.enums import (
    UNSETTLED_ORDER_STATUSES,
    OrderPurpose,
    OrderSide,
    OrderStatus,
    OrderType,
)

#: Rendered from the enum so the partial index and the reconciler agree.
UNSETTLED_STATUS_SQL = ", ".join(f"'{status.value}'" for status in sorted(UNSETTLED_ORDER_STATUSES))


class ExchangeOrder(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    __tablename__ = "exchange_order"
    __table_args__ = (
        UniqueConstraint(
            "exchange_account_id",
            "client_order_id",
            name="uq_exchange_order_exchange_account_id_client_order_id",
        ),
        # Partial: an order that has not reached the venue has no venue id, and
        # several such rows must be allowed to coexist.
        Index(
            "uq_exchange_order_exchange_id",
            "exchange_account_id",
            "exchange_order_id",
            unique=True,
            postgresql_where=text("exchange_order_id IS NOT NULL"),
        ),
        # The reconciler's work queue. Partial, so it indexes only what is
        # genuinely outstanding rather than every order ever placed.
        Index(
            "ix_exchange_order_unsettled",
            "exchange_account_id",
            "status",
            postgresql_where=text(f"status IN ({UNSETTLED_STATUS_SQL})"),
        ),
        Index("ix_exchange_order_trade_id_purpose", "trade_id", "purpose"),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("filled >= 0 AND filled <= amount", name="filled_within_amount"),
        CheckConstraint("price IS NULL OR price > 0", name="price_positive"),
        CheckConstraint(
            "trigger_price IS NULL OR trigger_price > 0", name="trigger_price_positive"
        ),
        CheckConstraint("submit_attempts >= 0", name="submit_attempts_non_negative"),
    )

    trade_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("trade.id", ondelete="CASCADE"), nullable=False
    )
    position_leg_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("position_leg.id", ondelete="SET NULL")
    )
    exchange_account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="RESTRICT"), nullable=False
    )

    #: ``sst-{trade_id}-{purpose}-{leg}-{uuid8}``. Generated before the call, so
    #: the ``sst-`` prefix also lets the reconciler recognise our own orphans on
    #: the venue and clean them up.
    client_order_id: Mapped[str] = mapped_column(String(48), nullable=False)
    exchange_order_id: Mapped[str | None] = mapped_column(ExternalId)

    symbol: Mapped[str] = mapped_column(Symbol, nullable=False)
    purpose: Mapped[OrderPurpose] = mapped_column(
        enum_column(OrderPurpose, name="order_purpose"), nullable=False
    )
    order_type: Mapped[OrderType] = mapped_column(
        enum_column(OrderType, name="order_type"), nullable=False
    )
    side: Mapped[OrderSide] = mapped_column(
        enum_column(OrderSide, name="order_side"), nullable=False
    )
    #: Every take-profit and stop leg is reduce-only, so an oversized leg can
    #: never flip the position instead of closing it.
    reduce_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    price: Mapped[Decimal | None] = mapped_column(Amount)
    trigger_price: Mapped[Decimal | None] = mapped_column(Amount)
    amount: Mapped[Decimal] = mapped_column(Amount, nullable=False)

    filled: Mapped[Decimal] = mapped_column(
        Amount, nullable=False, default=Decimal("0"), server_default=text("0")
    )
    avg_fill_price: Mapped[Decimal | None] = mapped_column(Amount)
    fee: Mapped[Decimal | None] = mapped_column(Usd)
    fee_currency: Mapped[str | None] = mapped_column(String(24))

    status: Mapped[OrderStatus] = mapped_column(
        enum_column(OrderStatus, name="order_status"),
        nullable=False,
        default=OrderStatus.INTENT,
        server_default=OrderStatus.INTENT.value,
    )
    submit_attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    #: Exact request and response, for the support question that always comes:
    #: "why did the exchange reject this".
    request_payload: Mapped[dict | None] = mapped_column(JSONB)
    response_payload: Mapped[dict | None] = mapped_column(JSONB)
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)

    placed_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    closed_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)

    @property
    def remaining(self) -> Decimal:
        return self.amount - self.filled


class Fill(Base, IdMixin, OwnerScopedMixin):
    """One execution reported by the venue.

    The unique constraint is the whole point: it turns duplicate delivery from a
    correctness problem into a no-op.
    """

    __tablename__ = "fill"
    __table_args__ = (
        UniqueConstraint(
            "exchange_account_id",
            "exchange_trade_id",
            name="uq_fill_exchange_account_id_exchange_trade_id",
        ),
        CheckConstraint("qty > 0 AND price > 0", name="qty_and_price_positive"),
        Index("ix_fill_trade_id_traded_at", "trade_id", "traded_at"),
    )

    exchange_account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="RESTRICT"), nullable=False
    )
    exchange_order_id_fk: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("exchange_order.id", ondelete="SET NULL")
    )
    trade_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("trade.id", ondelete="SET NULL")
    )

    #: The venue's own execution id. Nullable only for the paper adapter, which
    #: mints its own.
    exchange_trade_id: Mapped[str] = mapped_column(ExternalId, nullable=False)
    symbol: Mapped[str] = mapped_column(Symbol, nullable=False)

    price: Mapped[Decimal] = mapped_column(Amount, nullable=False)
    qty: Mapped[Decimal] = mapped_column(Amount, nullable=False)
    fee: Mapped[Decimal | None] = mapped_column(Usd)
    fee_currency: Mapped[str | None] = mapped_column(String(24))
    is_maker: Mapped[bool | None] = mapped_column(Boolean)
    #: As reported by the venue. Trusted over anything we compute ourselves,
    #: because the venue is the one holding the money.
    realized_pnl: Mapped[Decimal | None] = mapped_column(Usd)

    traded_at: Mapped[dt.datetime] = mapped_column(Timestamp, nullable=False)
