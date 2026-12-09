"""Stored rows in, pure values out.

Phase 3 built the decision -- the gates and the sizing -- as pure functions over
:class:`~src.trading.gates.GateContext`, :class:`~src.domain.risk.RiskSettings`
and :class:`~src.domain.signal.SignalIntent`, and deliberately did not build the
thing that fills them in. This is that thing, and it is a separate module for the
reason phase 3 gave: everything here does I/O or reads the ORM, and none of it
may leak back the other way. The planner still cannot see a database.

Two of these functions are subtle enough to say out loud.

**The multiplier scales risk, not quantity.** "Trade this channel at half size"
resolves to halving ``risk_value``, so a 1% profile becomes a 0.5% one and every
downstream number -- size, notional, margin, the projected loss -- follows from
the same single calculation. Scaling the finished quantity instead would leave
``planned_risk_usd`` describing a position that was never placed, and the risk
report would be wrong by exactly the multiplier.

**Inversion mirrors the levels, it does not merely flip the side.** A long at
100 with a stop at 95 is not a short at 100 with a stop at 95 -- that stop is on
the wrong side of the entry and the geometry check would refuse it. The
levels are reflected through the entry, which preserves the risk-to-reward the
channel described while pointing the trade the other way.

**The gate context is assembled inside the lock.** :func:`build_gate_context`
runs after ``daily_stat`` has been taken ``FOR UPDATE``, so the exposure counts
it reads cannot change under it. Calling it outside that transaction produces a
context that is merely a snapshot, which is the reference project's
max-positions race with extra steps.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from decimal import Decimal

from src.config.logging import get_logger
from src.config.timezones import local_date
from src.db.models.account import ExchangeAccount
from src.db.models.ops import DailyStat
from src.db.models.risk_profile import RiskProfile
from src.db.models.signal import ParsedSignal, SignalTarget
from src.db.uow import UnitOfWork
from src.domain.enums import EntryOrderType, TargetKind
from src.domain.money import ZERO, Market
from src.domain.risk import RiskSettings
from src.domain.signal import EntryZone, SignalIntent
from src.trading.gates import GateContext, GateSettings

log = get_logger(__name__)

ONE = Decimal(1)
TWO = Decimal(2)


class SignalNotActionableError(ValueError):
    """The stored parse cannot be turned into an intent at all.

    Distinct from a denial: a denial is a decision about a well-formed signal,
    while this means the row is missing something execution cannot proceed
    without -- no symbol, no side, no entry. Raised rather than returned so it
    cannot be mistaken for a trade that was considered and refused.
    """


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def risk_settings_from(profile: RiskProfile, *, size_multiplier: Decimal = ONE) -> RiskSettings:
    """The sizing half of a stored profile.

    ``entry_allocation`` and ``tp_shares`` are stored as arrays whose length the
    database CHECKs against ``max_entries`` and ``tp_count``, so they arrive
    already consistent and are simply carried across as tuples.
    """
    if size_multiplier <= ZERO:
        raise ValueError(f"size multiplier must be positive, got {size_multiplier}")

    return RiskSettings(
        risk_mode=profile.risk_mode,
        risk_value=profile.risk_value * size_multiplier,
        max_risk_pct=profile.max_risk_pct,
        max_sl_distance_pct=profile.max_sl_distance_pct,
        default_sl_pct=profile.default_sl_pct,
        use_signal_sl=profile.use_signal_sl,
        entry_mode=profile.entry_mode,
        max_entries=profile.max_entries,
        entry_allocation=tuple(profile.entry_allocation),
        tp_count=profile.tp_count,
        tp_shares=tuple(profile.tp_shares),
        use_signal_tp=profile.use_signal_tp,
        default_tp_pct=profile.default_tp_pct,
        default_sl_pips=profile.default_sl_pips,
        default_tp_pips=profile.default_tp_pips,
        enter_without_target=profile.enter_without_target,
        leverage_mode=profile.leverage_mode,
        leverage=profile.leverage,
        max_leverage=profile.max_leverage,
        slippage_bps=Decimal(profile.slippage_bps),
        max_margin_utilization_pct=profile.max_margin_utilization_pct,
        on_insufficient_margin=profile.on_insufficient_margin,
    )


def gate_settings_from(
    profile: RiskProfile, *, allow_parallel_same_symbol: bool = False
) -> GateSettings:
    """The checking half of the same profile.

    ``taker_fee_bps`` is not here and ``daily_sl_limit`` is not in the risk
    settings: the split follows what each half is asked at what moment, so a
    sizing test never has to invent a trading calendar and a gate test never has
    to invent a fee schedule.

    ``allow_parallel_same_symbol`` comes from the route rather than the profile
    -- it is a channel/owner setting resolved through the routing chain, not a
    risk-profile column, so it is passed in by the caller that resolved the
    route.
    """
    return GateSettings(
        allow_symbols=tuple(profile.allow_symbols),
        block_symbols=tuple(profile.block_symbols),
        side_filter=profile.side_filter,
        trade_window_from=profile.trade_window_from,
        trade_window_to=profile.trade_window_to,
        trade_days=tuple(profile.trade_days),
        timezone=profile.timezone,
        max_signal_age_seconds=profile.max_signal_age_seconds,
        daily_sl_limit=profile.daily_sl_limit,
        daily_loss_usd_limit=profile.daily_loss_usd_limit,
        daily_profit_target_usd=profile.daily_profit_target_usd,
        max_open_positions=profile.max_open_positions,
        max_open_positions_per_symbol=profile.max_open_positions_per_symbol,
        allow_parallel_same_symbol=allow_parallel_same_symbol,
        max_total_notional_usd=profile.max_total_notional_usd,
        max_position_notional_usd=profile.max_position_notional_usd,
        min_notional_usd=profile.min_notional_usd,
        cooldown_seconds_per_symbol=profile.cooldown_seconds_per_symbol,
    )


# ---------------------------------------------------------------------------
# The signal
# ---------------------------------------------------------------------------


def signal_intent_from(
    signal: ParsedSignal,
    targets: Sequence[SignalTarget],
    *,
    invert: bool = False,
) -> SignalIntent:
    """A stored parse as the value the risk engine takes.

    Targets arrive as rows in the order the channel listed them and are kept in
    that order; the ladder sorts them into the order they will be *reached*,
    which is not the same thing and is not this function's job.
    """
    if signal.symbol_canonical is None or signal.side is None:
        raise SignalNotActionableError(
            f"parsed signal {signal.id} has no canonical symbol or no side"
        )

    entries = tuple(
        EntryZone(price=row.price, price_hi=row.price_hi)
        for row in sorted(
            (row for row in targets if row.kind is TargetKind.ENTRY), key=lambda row: row.seq
        )
    )
    take_profits = tuple(
        row.price
        for row in sorted(
            (row for row in targets if row.kind is TargetKind.TP), key=lambda row: row.seq
        )
    )

    intent = SignalIntent(
        symbol=signal.symbol_canonical,
        side=signal.side,
        entries=entries,
        take_profits=take_profits,
        stop_loss=signal.stop_loss,
        leverage=signal.leverage_hint,
        signal_type=signal.signal_type,
        confidence=signal.confidence,
        close_pct=signal.close_pct,
        new_stop_loss=signal.new_sl,
        market_entry=signal.entry_type is EntryOrderType.MARKET,
        source={"parsed_signal_id": signal.id, "raw_message_id": signal.raw_message_id},
    )
    return invert_intent(intent) if invert else intent


def invert_intent(intent: SignalIntent) -> SignalIntent:
    """Take the other side of this signal, keeping its shape.

    Reflection through the first entry, so a long at 100 with a stop at 95 and a
    target at 110 becomes a short at 100 with a stop at 105 and a target at 90.
    The distances -- and therefore the risk-to-reward -- are exactly the ones the
    channel described; only the direction changed.

    A level that reflects to zero or below is dropped rather than clamped: it
    means the original was more than one whole entry away, and inventing a price
    for it would be inventing a trade. The stop reflecting that far is fatal,
    because a position without a stop is the one thing this system will not open.

    **The entries are mirrored too, and for a while they were not.** Only the
    stop and the targets were reflected while ``entries`` was passed through
    unchanged -- which is invisible on a single-entry signal, because the pivot
    *is* that entry and mirroring it returns it. Give it a ladder and it is
    wrong: a long scaling down into 100/98/96 inverted to a short still trying
    to add at 98 and 96, below where it opened, and the risk-to-reward this
    docstring promises to preserve was quietly not preserved -- the weighted
    entry moved one way while the stop moved the other. Every test here used one
    entry, which is why it survived.
    """
    if not intent.entries:
        raise SignalNotActionableError("cannot invert a signal with no entry")

    pivot = intent.entries[0].resolve(intent.side)

    def mirror(price: Decimal) -> Decimal:
        return TWO * pivot - price

    def mirror_zone(zone: EntryZone) -> EntryZone:
        """Reflect a zone, keeping it the right way up.

        Reflection reverses order, so the low edge becomes the high one.
        ``EntryZone`` refuses a zone whose high is below its low, so getting
        this backwards raises rather than returning something subtly wrong --
        but it still has to be swapped rather than merely survived.
        """
        low, high = mirror(zone.high), mirror(zone.low)
        if low <= ZERO:
            raise SignalNotActionableError(
                f"inverting this signal reflects an entry to {low}, which is not a price"
            )
        return EntryZone(price=low, price_hi=high if zone.is_zone else None)

    entries = tuple(mirror_zone(zone) for zone in intent.entries)

    stop = None
    if intent.stop_loss is not None:
        stop = mirror(intent.stop_loss)
        if stop <= ZERO:
            raise SignalNotActionableError(
                f"inverting this signal reflects the stop to {stop}, which is not a price"
            )

    take_profits = tuple(
        mirrored for price in intent.take_profits if (mirrored := mirror(price)) > ZERO
    )

    return SignalIntent(
        symbol=intent.symbol,
        side=intent.side.opposite,
        entries=entries,
        take_profits=take_profits,
        stop_loss=stop,
        leverage=intent.leverage,
        signal_type=intent.signal_type,
        confidence=intent.confidence,
        close_pct=intent.close_pct,
        new_stop_loss=mirror(intent.new_stop_loss) if intent.new_stop_loss is not None else None,
        market_entry=intent.market_entry,
        source={**intent.source, "inverted": True},
    )


# ---------------------------------------------------------------------------
# The world, as of this moment
# ---------------------------------------------------------------------------


async def build_gate_context(
    uow: UnitOfWork,
    *,
    now: dt.datetime,
    intent: SignalIntent,
    settings: GateSettings,
    account: ExchangeAccount,
    stat: DailyStat,
    market: Market | None,
    received_at: dt.datetime | None = None,
    expires_at: dt.datetime | None = None,
    is_duplicate: bool = False,
) -> GateContext:
    """Every fact the gates are allowed to look at, read in one transaction.

    ``stat`` must already be locked. It is passed in rather than fetched here so
    that the lock and the counters cannot be taken in two different transactions
    -- which would read as correct and serialise nothing.

    The exposure counts exclude the signal's own rows (``parsed_signal_id``
    rides in the intent's source): a tiered signal is one trade per entry rung,
    and the rung being decided must not count its already-placed siblings
    against the caps -- the gates judge the signal, not its own rungs.
    """
    state = await uow.system.get()
    account_id = account.id
    symbol = intent.symbol
    this_signal = intent.source.get("parsed_signal_id")
    except_signal = int(this_signal) if isinstance(this_signal, (int, str)) else None

    return GateContext(
        now=now,
        signal=intent,
        settings=settings,
        trading_enabled=state.trading_enabled,
        kill_switch_engaged=state.kill_switch_engaged,
        soft_pause_until=state.soft_pause_until,
        account_enabled=account.is_enabled,
        account_health=account.health_status,
        breaker_state=account.breaker_state,
        signal_received_at=received_at,
        signal_expires_at=expires_at,
        is_duplicate=is_duplicate,
        market=market,
        open_positions_total=await uow.trades.count_active_for_account(
            account_id, except_signal_id=except_signal
        ),
        open_positions_for_symbol=await uow.trades.count_active_for_symbol(
            exchange_account_id=account_id, symbol=symbol, except_signal_id=except_signal
        ),
        slot_occupied=(
            await uow.trades.find_open_slot(
                exchange_account_id=account_id,
                symbol=symbol,
                side=intent.side,
                except_signal_id=except_signal,
            )
            is not None
        ),
        # Portfolio-wide, not per account: three accounts each risking 1% of
        # their own balance is 3% of the portfolio on one signal, and this is
        # the only number that knows that.
        open_notional_usd=await uow.trades.open_notional_usd(),
        last_trade_at_for_symbol=await uow.trades.last_opened_at_for_symbol(
            exchange_account_id=account_id, symbol=symbol, except_signal_id=except_signal
        ),
        daily_sl_count=stat.sl_count,
        daily_realized_pnl_usd=stat.realized_pnl_usd,
    )


__all__ = [
    "SignalNotActionableError",
    "build_gate_context",
    "gate_settings_from",
    "invert_intent",
    "local_date",
    "risk_settings_from",
    "signal_intent_from",
]
