"""Named, reusable risk profiles.

Resolution order for any trade is
``channel_account_routing.risk_profile_id`` -> ``exchange_account.risk_profile_id``
-> the owner's default. The table is built for several, so a channel can be
pointed at its own rules without touching anything else.

**Today there is exactly one row, and it is not named on screen.** The seed used
to write "Conservative" and "Aggressive" as two profiles on the argument that
those are things a person can reason about -- but the Mini App edits
``profiles.find(is_default)`` and only that, so the second was an orphan nobody
could choose, and the name stopped describing the rules the moment a gate was
edited. The two postures are now templates that fill the settings form:
:mod:`src.domain.templates`, and ADR-013 for the reasoning. The columns below are
unchanged; what changed is how many rows exist and who names them.

Whatever profile resolves is **snapshotted onto the trade** at decision time
(``trade.risk_profile_snapshot``), so editing a profile can never rewrite the
history of trades already taken under the old one.
"""

from __future__ import annotations

import json
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Integer,
    Numeric,
    SmallInteger,
    String,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Amount, Pct, Usd, enum_column
from src.domain.enums import (
    EntryMode,
    EntryOrderType,
    LeverageMode,
    MarginMode,
    OnEdit,
    OnInsufficientMargin,
    OnUnprotected,
    RiskMode,
    SideFilter,
)

#: The client-approved trailing behaviour from the MT5 project, expressed as data:
#: on TP1, move the stop to entry (risk-free); on TP2 of a three-target signal,
#: move it to TP1 (locks the first target's profit). Encoding it as rules rather
#: than code means a different scheme is a settings change, not a release.
DEFAULT_TRAILING_RULES = [
    {"on": "tp", "index": 1, "action": "sl_to_entry", "offset_pct": "0"},
    {"on": "tp", "index": 2, "action": "sl_to_tp", "tp_index": 1, "min_tp_count": 3},
]

# Derived from the constant above so the two can never drift.
#
# The spacing is load-bearing. SQLAlchemy's ``text()`` reads ``:name`` as a bind
# parameter, and JSON is made of colons: with compact separators ``"index":1``
# parses as a bind parameter named ``1``, which is unbound and renders as the
# literal ``NULL`` -- producing a server default that is not valid JSON at all.
# ``json.dumps`` default separators put a space after every colon, which no bind
# parameter pattern can match, and unlike backslash-escaping it survives the
# round trip through Alembic's autogenerate into the migration file.
# ``tests/unit/test_jsonb_defaults.py`` renders every JSONB default and parses it,
# so a well-meaning "let us compact this" cannot quietly reintroduce the bug.
_DEFAULT_TRAILING_SQL = "'" + json.dumps(DEFAULT_TRAILING_RULES) + "'::jsonb"


class RiskProfile(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    __tablename__ = "risk_profile"
    __table_args__ = (
        UniqueConstraint("owner_id", "name", name="uq_risk_profile_owner_id_name"),
        # --- shape invariants the application must never be able to violate ---
        CheckConstraint("tp_count BETWEEN 1 AND 5", name="tp_count_range"),
        CheckConstraint(
            "array_length(tp_shares, 1) = tp_count",
            name="tp_shares_length_matches_count",
        ),
        CheckConstraint("sst_num_sum(tp_shares) = 100", name="tp_shares_sum_100"),
        CheckConstraint("max_entries BETWEEN 1 AND 10", name="max_entries_range"),
        CheckConstraint(
            "array_length(entry_allocation, 1) = max_entries",
            name="entry_allocation_length_matches_max_entries",
        ),
        CheckConstraint("sst_num_sum(entry_allocation) = 100", name="entry_allocation_sum_100"),
        # --- value invariants ---
        CheckConstraint("risk_value > 0", name="risk_value_positive"),
        CheckConstraint("leverage >= 1", name="leverage_min"),
        CheckConstraint("max_leverage >= leverage", name="max_leverage_gte_leverage"),
        CheckConstraint("max_sl_distance_pct > 0", name="max_sl_distance_positive"),
        CheckConstraint("slippage_bps >= 0", name="slippage_non_negative"),
        CheckConstraint(
            "trade_window_from BETWEEN 0 AND 23 AND trade_window_to BETWEEN 0 AND 23",
            name="trade_window_hours",
        ),
        CheckConstraint("daily_sl_limit >= 0", name="daily_sl_limit_non_negative"),
        CheckConstraint("max_open_positions >= 0", name="max_open_positions_non_negative"),
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False)
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    # ---------------------------------------------------------------- sizing
    risk_mode: Mapped[RiskMode] = mapped_column(
        enum_column(RiskMode, name="risk_mode"),
        nullable=False,
        default=RiskMode.PERCENT_BALANCE,
        server_default=RiskMode.PERCENT_BALANCE.value,
    )
    #: Interpreted per ``risk_mode``: a percentage, a USD amount, or a quantity.
    risk_value: Mapped[Decimal] = mapped_column(
        Amount, nullable=False, default=Decimal("1"), server_default=text("1")
    )
    #: Hard ceiling on implied risk, checked even in the notional-sizing modes.
    max_risk_pct: Mapped[Decimal] = mapped_column(
        Pct, nullable=False, default=Decimal("3"), server_default=text("3")
    )
    on_insufficient_margin: Mapped[OnInsufficientMargin] = mapped_column(
        enum_column(OnInsufficientMargin, name="on_insufficient_margin"),
        nullable=False,
        default=OnInsufficientMargin.SHRINK,
        server_default=OnInsufficientMargin.SHRINK.value,
    )
    #: Fraction of free margin a single trade may consume.
    max_margin_utilization_pct: Mapped[Decimal] = mapped_column(
        Pct, nullable=False, default=Decimal("50"), server_default=text("50")
    )

    # ------------------------------------------------------- leverage/margin
    leverage_mode: Mapped[LeverageMode] = mapped_column(
        enum_column(LeverageMode, name="leverage_mode"),
        nullable=False,
        default=LeverageMode.FROM_SIGNAL_CAPPED,
        server_default=LeverageMode.FROM_SIGNAL_CAPPED.value,
    )
    leverage: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default=text("5")
    )
    max_leverage: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20, server_default=text("20")
    )
    margin_mode: Mapped[MarginMode] = mapped_column(
        enum_column(MarginMode, name="margin_mode"),
        nullable=False,
        default=MarginMode.ISOLATED,
        server_default=MarginMode.ISOLATED.value,
    )

    # ------------------------------------------------------------- TP ladder
    tp_count: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=3, server_default=text("3")
    )
    #: Percentage of the filled position closed at each target. Must sum to 100 --
    #: enforced by CHECK, not by hoping the UI validated it.
    tp_shares: Mapped[list[Decimal]] = mapped_column(
        ARRAY(Pct),
        nullable=False,
        default=lambda: [Decimal("50"), Decimal("30"), Decimal("20")],
        server_default=text("ARRAY[50,30,20]::numeric[]"),
    )

    # ----------------------------------------------------------- SL/TP source
    use_signal_sl: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    use_signal_tp: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    #: Whether a signal whose every target is already behind the entry may open
    #: with no take-profit. Off by default: such a signal is refused rather than
    #: turned into a stop-only trade (owner request, 2026-12-09).
    enter_without_target: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    #: Fallback stop distance when the signal carries none.
    default_sl_pct: Mapped[Decimal] = mapped_column(
        Pct, nullable=False, default=Decimal("2"), server_default=text("2")
    )
    #: Fallback target distances, strictly increasing. Kept for the historical
    #: ladder shape; the single default_tp_pct is what a signal with no target
    #: uses now.
    default_tp_pcts: Mapped[list[Decimal]] = mapped_column(
        ARRAY(Pct),
        nullable=False,
        default=lambda: [Decimal("1"), Decimal("2"), Decimal("3")],
        server_default=text("ARRAY[1,2,3]::numeric[]"),
    )
    #: Fallback target distance on a crypto venue, as a percentage of the entry.
    default_tp_pct: Mapped[Decimal] = mapped_column(
        Pct, nullable=False, default=Decimal("3"), server_default=text("3")
    )
    #: Fallback stop/target distances on a broker, in the symbol's own pip size
    #: (``SymbolSpec.pip_size``; 0.0001 on a five-digit EURUSD, 0.01 on gold).
    #: A signal that carries neither gets this instead of a percentage.
    default_sl_pips: Mapped[Decimal] = mapped_column(
        Numeric(10, 6), nullable=False, default=Decimal("20"), server_default=text("20")
    )
    default_tp_pips: Mapped[Decimal] = mapped_column(
        Numeric(10, 6), nullable=False, default=Decimal("40"), server_default=text("40")
    )
    #: A stop further away than this is treated as a parse error, not a wide stop.
    max_sl_distance_pct: Mapped[Decimal] = mapped_column(
        Pct, nullable=False, default=Decimal("10"), server_default=text("10")
    )

    # --------------------------------------------------------------- entries
    entry_mode: Mapped[EntryMode] = mapped_column(
        enum_column(EntryMode, name="entry_mode"),
        nullable=False,
        default=EntryMode.FIRST_ONLY,
        server_default=EntryMode.FIRST_ONLY.value,
    )
    max_entries: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=3, server_default=text("3")
    )
    #: How the (single) risk budget is split across entries. Sums to 100.
    entry_allocation: Mapped[list[Decimal]] = mapped_column(
        ARRAY(Pct),
        nullable=False,
        default=lambda: [Decimal("50"), Decimal("30"), Decimal("20")],
        server_default=text("ARRAY[50,30,20]::numeric[]"),
    )
    order_type: Mapped[EntryOrderType] = mapped_column(
        enum_column(EntryOrderType, name="entry_order_type"),
        nullable=False,
        default=EntryOrderType.LIMIT,
        server_default=EntryOrderType.LIMIT.value,
    )
    #: Abort rather than fill this far from the intended entry.
    slippage_bps: Mapped[int] = mapped_column(
        Integer, nullable=False, default=20, server_default=text("20")
    )

    # -------------------------------------------------------------- trailing
    trailing_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    trailing_rules: Mapped[list[dict]] = mapped_column(
        JSONB,
        nullable=False,
        default=lambda: [dict(rule) for rule in DEFAULT_TRAILING_RULES],
        server_default=text(_DEFAULT_TRAILING_SQL),
    )

    # ----------------------------------------------------------------- gates
    daily_sl_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3, server_default=text("3")
    )
    daily_loss_usd_limit: Mapped[Decimal | None] = mapped_column(Usd)
    daily_profit_target_usd: Mapped[Decimal | None] = mapped_column(Usd)

    max_open_positions: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default=text("5")
    )
    max_open_positions_per_symbol: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    max_total_notional_usd: Mapped[Decimal | None] = mapped_column(Usd)
    max_position_notional_usd: Mapped[Decimal | None] = mapped_column(Usd)
    min_notional_usd: Mapped[Decimal | None] = mapped_column(Usd)
    cooldown_seconds_per_symbol: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    # ------------------------------------------------------- time and symbol
    trade_window_from: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=0, server_default=text("0")
    )
    trade_window_to: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=23, server_default=text("23")
    )
    #: ISO weekdays (1 = Monday). Empty means every day.
    trade_days: Mapped[list[int]] = mapped_column(
        ARRAY(SmallInteger),
        nullable=False,
        default=list,
        server_default=text("'{}'::smallint[]"),
    )
    #: Evaluated in this timezone, so "no trading after midnight" means the
    #: owner's midnight rather than UTC's.
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Asia/Tehran", server_default="Asia/Tehran"
    )

    #: Empty allow-list means "anything not blocked".
    allow_symbols: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), nullable=False, default=list, server_default=text("'{}'::varchar[]")
    )
    block_symbols: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), nullable=False, default=list, server_default=text("'{}'::varchar[]")
    )
    side_filter: Mapped[SideFilter] = mapped_column(
        enum_column(SideFilter, name="side_filter"),
        nullable=False,
        default=SideFilter.BOTH,
        server_default=SideFilter.BOTH.value,
    )

    # ------------------------------------------------------ signal lifecycle
    #: How long an unfilled entry order stays alive.
    signal_expiration_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=60, server_default=text("60")
    )
    #: Refuse a signal that reached us later than this. A stale crypto entry is
    #: not a discount, it is a different trade.
    max_signal_age_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=300, server_default=text("300")
    )
    on_edit: Mapped[OnEdit] = mapped_column(
        enum_column(OnEdit, name="on_edit"),
        nullable=False,
        default=OnEdit.AMEND,
        server_default=OnEdit.AMEND.value,
    )
    on_unprotected: Mapped[OnUnprotected] = mapped_column(
        enum_column(OnUnprotected, name="on_unprotected"),
        nullable=False,
        default=OnUnprotected.CLOSE,
        server_default=OnUnprotected.CLOSE.value,
    )
