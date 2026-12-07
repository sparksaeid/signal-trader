"""Trades and their take-profit ladder.

A *trade* is one entry rung of one signal acting on one account. The two
constraints on this table are load-bearing:

* ``uq_trade_parsed_signal_id_exchange_account_id_entry_seq`` -- one signal can
  never produce two trades for the same rung on the same account, no matter how
  many times it is delivered or retried. Since 2026-09-29 a tiered signal
  produces one trade per entry rung, so the old one-trade-per-signal constraint
  became one-trade-per-rung.
* ``uq_trade_open_slot`` -- a *partial* unique index over the statuses that own
  a position, now keyed by rung too. Two concurrent signals for the same symbol
  cannot both pass a max-positions check and both open, because the second
  insert fails; two rungs of the *same* signal can, which is what the rung in
  the key buys. The reference implementation did a read-then-write with no lock
  and lost that race.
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
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Amount, Pct, Symbol, Timestamp, Usd, enum_column
from src.domain.enums import (
    ACTIVE_TRADE_STATUSES,
    BracketMode,
    ExitReason,
    LegKind,
    LegStatus,
    MarginMode,
    Side,
    TradeMode,
    TradeStatus,
)

#: Rendered from the enum so the index and the Python predicate cannot drift.
#: Changing ``ACTIVE_TRADE_STATUSES`` therefore requires a migration, which is
#: exactly the amount of friction that decision deserves.
ACTIVE_STATUS_SQL = ", ".join(f"'{status.value}'" for status in sorted(ACTIVE_TRADE_STATUSES))


class Trade(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    __tablename__ = "trade"
    __table_args__ = (
        UniqueConstraint(
            "parsed_signal_id",
            "exchange_account_id",
            "entry_seq",
            name="uq_trade_parsed_signal_id_exchange_account_id_entry_seq",
        ),
        Index(
            "uq_trade_open_slot",
            "exchange_account_id",
            "symbol",
            "side",
            "parsed_signal_id",
            "entry_seq",
            unique=True,
            postgresql_where=text(f"status IN ({ACTIVE_STATUS_SQL})"),
        ),
        Index("ix_trade_owner_id_status", "owner_id", "status"),
        Index("ix_trade_exchange_account_id_status", "exchange_account_id", "status"),
        Index("ix_trade_exchange_position", "exchange_account_id", "exchange_position_id"),
        Index("ix_trade_channel_id_created_at", "channel_id", "created_at"),
        Index("ix_trade_closed_at", "closed_at"),
        # The reconciler's work queue: trades that hold a position but have no
        # confirmed stop. Partial, so it stays tiny and the 1 Hz watchdog is free.
        Index(
            "ix_trade_unprotected",
            "opened_at",
            postgresql_where=text("status IN ('open', 'scaling_out') AND sl_confirmed = false"),
        ),
        CheckConstraint("leverage >= 1", name="leverage_min"),
        CheckConstraint("entry_seq >= 1", name="entry_seq_min"),
        CheckConstraint("filled_qty >= 0 AND closed_qty >= 0", name="quantities_non_negative"),
        CheckConstraint("closed_qty <= filled_qty", name="closed_not_more_than_filled"),
        # A denied trade must say why, and a trade that is not denied must not
        # carry a reason. Half-populated states are how reports start lying.
        CheckConstraint(
            "(status = 'denied') = (deny_reason IS NOT NULL)",
            name="deny_reason_iff_denied",
        ),
    )

    # ------------------------------------------------------------- provenance
    parsed_signal_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("parsed_signal.id", ondelete="SET NULL")
    )
    #: Which entry rung of the signal this trade is, 1-based. A tiered signal
    #: becomes one trade per rung; every other signal has exactly rung 1. Part
    #: of both uniqueness keys above.
    entry_seq: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=1, server_default=text("1")
    )
    channel_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("channel.id", ondelete="SET NULL")
    )
    exchange_account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="RESTRICT"), nullable=False
    )

    #: The resolved risk settings, frozen at decision time. Without this, editing
    #: a profile silently rewrites the meaning of every historical trade.
    risk_profile_snapshot: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    # ---------------------------------------------------------------- market
    symbol: Mapped[str] = mapped_column(Symbol, nullable=False)
    #: The venue's own spelling, kept for logs and support questions.
    exchange_symbol: Mapped[str | None] = mapped_column(Symbol)
    #: The venue's position/entry ticket, when it has one. The reconciler uses
    #: it to tell two parallel positions in one slot apart; legacy rows and
    #: venues without tickets fall back to `(symbol, side)`.
    exchange_position_id: Mapped[str | None] = mapped_column(String(64))
    side: Mapped[Side] = mapped_column(enum_column(Side, name="trade_side"), nullable=False)
    mode: Mapped[TradeMode] = mapped_column(
        enum_column(TradeMode, name="trade_mode"),
        nullable=False,
        default=TradeMode.PAPER,
        server_default=TradeMode.PAPER.value,
    )

    # ----------------------------------------------------------------- state
    status: Mapped[TradeStatus] = mapped_column(
        enum_column(TradeStatus, name="trade_status"),
        nullable=False,
        default=TradeStatus.DRAFT,
        server_default=TradeStatus.DRAFT.value,
    )
    #: A stable code from the deny-code catalogue. Deliberately a plain string
    #: rather than a CHECK: gates are added every phase, and a new gate should
    #: not require a migration.
    deny_reason: Mapped[str | None] = mapped_column(String(64))
    deny_details: Mapped[dict | None] = mapped_column(JSONB)

    # ------------------------------------------------------- venue behaviour
    leverage: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    margin_mode: Mapped[MarginMode] = mapped_column(
        enum_column(MarginMode, name="trade_margin_mode"),
        nullable=False,
        default=MarginMode.ISOLATED,
        server_default=MarginMode.ISOLATED.value,
    )
    #: Whether the stop is held by the venue or by this process. Recorded per
    #: trade because it changes what a crash means for this position.
    bracket_mode: Mapped[BracketMode] = mapped_column(
        enum_column(BracketMode, name="bracket_mode"),
        nullable=False,
        default=BracketMode.NATIVE,
        server_default=BracketMode.NATIVE.value,
    )

    # -------------------------------------------------------------- sizing
    planned_qty: Mapped[Decimal | None] = mapped_column(Amount)
    planned_notional_usd: Mapped[Decimal | None] = mapped_column(Usd)
    #: What we intended to lose if the stop hits. The number every risk report
    #: should be measured against, and the one the reference never computed.
    planned_risk_usd: Mapped[Decimal | None] = mapped_column(Usd)

    avg_entry_price: Mapped[Decimal | None] = mapped_column(Amount)
    filled_qty: Mapped[Decimal] = mapped_column(
        Amount, nullable=False, default=Decimal("0"), server_default=text("0")
    )
    closed_qty: Mapped[Decimal] = mapped_column(
        Amount, nullable=False, default=Decimal("0"), server_default=text("0")
    )

    # ------------------------------------------------------------ protection
    sl_price: Mapped[Decimal | None] = mapped_column(Amount)
    #: Kept separately from ``sl_price`` so that R-multiples stay honest after
    #: trailing has moved the live stop to break-even.
    initial_sl_price: Mapped[Decimal | None] = mapped_column(Amount)
    #: True only once the venue has acknowledged the stop, or the emulated stop
    #: is armed. The watchdog escalates anything holding a position without it.
    sl_confirmed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    # ------------------------------------------------------------- accounting
    realized_pnl: Mapped[Decimal] = mapped_column(
        Usd, nullable=False, default=Decimal("0"), server_default=text("0")
    )
    fees_paid: Mapped[Decimal] = mapped_column(
        Usd, nullable=False, default=Decimal("0"), server_default=text("0")
    )
    #: Perpetuals charge funding every few hours. Excluding it makes an equity
    #: curve that looks better than the account.
    funding_paid: Mapped[Decimal] = mapped_column(
        Usd, nullable=False, default=Decimal("0"), server_default=text("0")
    )
    exit_reason: Mapped[ExitReason | None] = mapped_column(
        enum_column(ExitReason, name="exit_reason")
    )

    # ------------------------------------------------------------------ time
    opened_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    closed_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    expires_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)

    correlation_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    notes: Mapped[str | None] = mapped_column(Text)

    @property
    def remaining_qty(self) -> Decimal:
        return self.filled_qty - self.closed_qty

    @property
    def is_protected(self) -> bool:
        return self.sl_confirmed and self.sl_price is not None


class PositionLeg(Base, IdMixin):
    """One rung of the take-profit ladder, or the stop.

    Sized from **filled** quantity rather than planned, and re-derived on every
    entry fill: a partially filled entry must not leave reduce-only orders sized
    for a position that does not exist.
    """

    __tablename__ = "position_leg"
    __table_args__ = (
        UniqueConstraint(
            "trade_id", "kind", "leg_index", name="uq_position_leg_trade_id_kind_leg_index"
        ),
        CheckConstraint("planned_qty >= 0 AND filled_qty >= 0", name="quantities_non_negative"),
        CheckConstraint("filled_qty <= planned_qty", name="filled_not_more_than_planned"),
        CheckConstraint(
            "share_pct IS NULL OR (share_pct > 0 AND share_pct <= 100)",
            name="share_pct_range",
        ),
        Index("ix_position_leg_trade_id_status", "trade_id", "status"),
    )

    trade_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("trade.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[LegKind] = mapped_column(enum_column(LegKind, name="leg_kind"), nullable=False)
    #: 1-based within its kind. The stop is always index 1.
    leg_index: Mapped[int] = mapped_column(SmallInteger, nullable=False)

    target_price: Mapped[Decimal | None] = mapped_column(Amount)
    #: The profile's share for this rung, kept for reporting even after the
    #: quantity has been rounded to the venue's step size.
    share_pct: Mapped[Decimal | None] = mapped_column(Pct)

    planned_qty: Mapped[Decimal] = mapped_column(
        Amount, nullable=False, default=Decimal("0"), server_default=text("0")
    )
    filled_qty: Mapped[Decimal] = mapped_column(
        Amount, nullable=False, default=Decimal("0"), server_default=text("0")
    )

    status: Mapped[LegStatus] = mapped_column(
        enum_column(LegStatus, name="leg_status"),
        nullable=False,
        default=LegStatus.PENDING,
        server_default=LegStatus.PENDING.value,
    )
    realized_pnl: Mapped[Decimal | None] = mapped_column(Usd)
    hit_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
