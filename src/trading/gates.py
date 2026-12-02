"""Pre-trade checks. Every one of them fails closed.

A gate answers one question and returns a :class:`~src.domain.deny.Denial` or
``None``. That is the whole shape, and it buys three things:

**They are pure.** A gate reads a :class:`GateContext` and nothing else -- no
database, no exchange, no clock of its own. Everything it needs was fetched
before it ran, which is what lets a test express "the daily loss limit was
already hit" as one field instead of a fixture, and what lets the executor take
a single ``SELECT ... FOR UPDATE`` on ``daily_stat`` and evaluate the whole
pipeline inside that one lock.

**They fail closed.** :func:`run` wraps every gate: an exception becomes
``GATE_ERROR`` and the trade is denied. A check that could not be evaluated has
not passed. The reference project's gates were written as ``if not
check(): return`` inside a ``try`` that swallowed everything, so a database
hiccup during the daily-loss check read as "no loss today".

**They are ordered.** Cheapest and most global first: the kill switch before the
account, the account before the signal, the signal before anything that needs a
price. A denied signal should cost one comparison, not a round trip.

There are two pipelines, because some questions cannot be asked before the size
is known. :func:`evaluate_pre_trade` runs before sizing; :func:`evaluate_sized`
runs after, on the numbers sizing actually produced.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from src.config.logging import get_logger
from src.config.timezones import resolve as resolve_timezone
from src.domain.deny import Denial, DenyCode
from src.domain.enums import BreakerState, HealthStatus, Side, SideFilter
from src.domain.money import ZERO, Market
from src.domain.risk import Sizing
from src.domain.signal import SignalIntent

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class GateSettings:
    """The part of a ``RiskProfile`` the gates read.

    Separate from :class:`~src.domain.risk.RiskSettings` because the two are
    asked at different moments and by different code, and bundling them would
    mean a sizing test had to invent a trading calendar.
    """

    allow_symbols: tuple[str, ...] = ()
    block_symbols: tuple[str, ...] = ()
    side_filter: SideFilter = SideFilter.BOTH

    trade_window_from: int = 0
    trade_window_to: int = 23
    #: ISO weekdays, 1 = Monday. Empty means every day.
    trade_days: tuple[int, ...] = ()
    timezone: str = "Asia/Tehran"

    max_signal_age_seconds: int = 300
    #: Phase 4 puts this on the profile, when the parser starts reporting one.
    min_confidence: Decimal = ZERO

    daily_sl_limit: int = 3
    daily_loss_usd_limit: Decimal | None = None
    daily_profit_target_usd: Decimal | None = None

    max_open_positions: int = 5
    max_open_positions_per_symbol: int = 1
    #: Trade a signal similar to one already holding a slot: a second (third,
    #: ...) active position on the same account, symbol and side. Global
    #: default with a per-channel override, resolved in the route. On, it is
    #: the per-symbol cap this switch overrides -- that cap governed the first
    #: position and governs again when the switch is off; the TOTAL cap binds
    #: either way. Off, the slot rule holds and a similar signal is denied
    #: POSITION_ALREADY_OPEN.
    allow_parallel_same_symbol: bool = False
    max_total_notional_usd: Decimal | None = None
    max_position_notional_usd: Decimal | None = None
    min_notional_usd: Decimal | None = None
    cooldown_seconds_per_symbol: int = 0


@dataclass(frozen=True, slots=True)
class GateContext:
    """Everything the gates are allowed to look at, fetched before they run.

    Deliberately flat and boring. A gate that could reach for one more fact is a
    gate that could raise, block, or be slow inside a database lock.
    """

    now: dt.datetime
    signal: SignalIntent
    settings: GateSettings

    # -- system ------------------------------------------------------------
    trading_enabled: bool = True
    kill_switch_engaged: bool = False
    soft_pause_until: dt.datetime | None = None

    # -- account -----------------------------------------------------------
    account_enabled: bool = True
    account_health: HealthStatus = HealthStatus.HEALTHY
    breaker_state: BreakerState = BreakerState.CLOSED

    # -- the signal's provenance -------------------------------------------
    signal_received_at: dt.datetime | None = None
    signal_expires_at: dt.datetime | None = None
    is_duplicate: bool = False

    # -- market ------------------------------------------------------------
    #: ``None`` means the venue does not list this symbol.
    market: Market | None = None

    # -- exposure, already counted -----------------------------------------
    open_positions_total: int = 0
    open_positions_for_symbol: int = 0
    #: An active trade already holds this (symbol, side) slot. In hedge mode the
    #: opposite side is a different slot and is not blocked by this.
    slot_occupied: bool = False
    open_notional_usd: Decimal = ZERO
    last_trade_at_for_symbol: dt.datetime | None = None

    # -- today -------------------------------------------------------------
    daily_sl_count: int = 0
    daily_realized_pnl_usd: Decimal = ZERO

    def local_now(self) -> dt.datetime:
        """``now`` in the profile's timezone.

        The trade window is the owner's clock, not UTC's. The reference project
        compared a naive ``utcnow()`` against a local hour and shifted every
        window by the offset.

        **Raises** if the zone cannot be resolved, and that is deliberate. The
        first draft of this method fell back to UTC, which looked defensive and
        was worse: on Windows and on slim container images there is no system
        timezone database at all, so ``Asia/Tehran`` raises and the fallback
        silently ran every window 3.5 hours early. The gate runner turns this
        into ``GATE_ERROR`` and denies -- a check that cannot be evaluated has
        not passed. ``tzdata`` is a dependency so it should never happen, and
        :mod:`src.config.timezones` resolves it at startup so that it is a
        warm dictionary lookup here rather than a file read on the event loop.
        """
        return self.now.astimezone(resolve_timezone(self.settings.timezone))


Gate = Callable[[GateContext], Denial | None]


# ---------------------------------------------------------------------------
# System and account
# ---------------------------------------------------------------------------


def gate_kill_switch(context: GateContext) -> Denial | None:
    if context.kill_switch_engaged:
        return Denial(DenyCode.KILL_SWITCH)
    if not context.trading_enabled:
        return Denial(DenyCode.TRADING_DISABLED)
    if context.soft_pause_until is not None and context.now < context.soft_pause_until:
        return Denial(DenyCode.SOFT_PAUSED, {"until": context.soft_pause_until.isoformat()})
    return None


def gate_account(context: GateContext) -> Denial | None:
    if not context.account_enabled:
        return Denial(DenyCode.ACCOUNT_DISABLED)
    if context.breaker_state is not BreakerState.CLOSED:
        return Denial(DenyCode.BREAKER_OPEN, {"state": context.breaker_state.value})
    # DEGRADED still trades: it means slow or partially answering, not wrong.
    # UNKNOWN does not -- an account we have never successfully reached is not
    # an account we should be sizing positions against.
    if context.account_health not in (HealthStatus.HEALTHY, HealthStatus.DEGRADED):
        return Denial(DenyCode.ACCOUNT_UNHEALTHY, {"health": context.account_health.value})
    return None


# ---------------------------------------------------------------------------
# The signal
# ---------------------------------------------------------------------------


def gate_actionable(context: GateContext) -> Denial | None:
    signal = context.signal
    if not signal.is_open:
        return Denial(DenyCode.NOT_ACTIONABLE, {"type": signal.signal_type.value})
    # A market entry needs no price: "enter now" is the instruction.
    if not signal.symbol or not (signal.entries or signal.market_entry):
        return Denial(DenyCode.NO_ENTRIES)
    return None


def gate_symbol_known(context: GateContext) -> Denial | None:
    """The venue must actually list this market.

    Checked before anything that needs a tick size, so an unlisted symbol costs
    one dictionary lookup rather than a rejected order.
    """
    if context.market is None:
        return Denial(DenyCode.UNKNOWN_SYMBOL, {"symbol": context.signal.symbol})
    return None


def gate_symbol_filters(context: GateContext) -> Denial | None:
    symbol = context.signal.symbol
    settings = context.settings

    if symbol in settings.block_symbols:
        return Denial(DenyCode.SYMBOL_BLOCKED, {"symbol": symbol})
    # An empty allow list means "anything not blocked", which is the sane
    # default -- an empty list read as "nothing allowed" would silently stop all
    # trading the moment someone cleared the field.
    if settings.allow_symbols and symbol not in settings.allow_symbols:
        return Denial(DenyCode.SYMBOL_NOT_ALLOWED, {"symbol": symbol})
    return None


def gate_side_filter(context: GateContext) -> Denial | None:
    side = context.signal.side
    allowed = context.settings.side_filter
    if allowed is SideFilter.LONG_ONLY and side is not Side.LONG:
        return Denial(DenyCode.SIDE_FILTERED, {"side": side.value, "filter": allowed.value})
    if allowed is SideFilter.SHORT_ONLY and side is not Side.SHORT:
        return Denial(DenyCode.SIDE_FILTERED, {"side": side.value, "filter": allowed.value})
    return None


def gate_confidence(context: GateContext) -> Denial | None:
    minimum = context.settings.min_confidence
    if minimum > ZERO and context.signal.confidence < minimum:
        return Denial(
            DenyCode.LOW_CONFIDENCE,
            {"confidence": str(context.signal.confidence), "minimum": str(minimum)},
        )
    return None


def gate_freshness(context: GateContext) -> Denial | None:
    """A stale crypto entry is not a discount, it is a different trade."""
    if context.signal_expires_at is not None and context.now >= context.signal_expires_at:
        return Denial(
            DenyCode.SIGNAL_EXPIRED, {"expired_at": context.signal_expires_at.isoformat()}
        )

    if context.signal_received_at is None:
        return None
    age = (context.now - context.signal_received_at).total_seconds()
    if age > context.settings.max_signal_age_seconds:
        return Denial(
            DenyCode.SIGNAL_TOO_OLD,
            {"age_seconds": int(age), "limit_seconds": context.settings.max_signal_age_seconds},
        )
    return None


def gate_duplicate(context: GateContext) -> Denial | None:
    if context.is_duplicate:
        return Denial(DenyCode.DUPLICATE_SIGNAL)
    return None


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------


def gate_trade_window(context: GateContext) -> Denial | None:
    """Hours and weekdays, in the owner's timezone."""
    settings = context.settings
    local = context.local_now()

    if settings.trade_days and local.isoweekday() not in settings.trade_days:
        return Denial(
            DenyCode.WEEKDAY_NOT_ALLOWED,
            {"weekday": local.isoweekday(), "allowed": list(settings.trade_days)},
        )

    start, end = settings.trade_window_from, settings.trade_window_to
    hour = local.hour
    # A window that wraps midnight (22 -> 4) is inclusive of both ends and is
    # the common case for a night-session rule, so it is handled rather than
    # being an invalid configuration nobody notices until 3am.
    inside = start <= hour <= end if start <= end else (hour >= start or hour <= end)
    if not inside:
        return Denial(
            DenyCode.OUTSIDE_TRADE_WINDOW,
            {"hour": hour, "from": start, "to": end, "tz": settings.timezone},
        )
    return None


def gate_cooldown(context: GateContext) -> Denial | None:
    """Stops a channel re-posting the same idea into three positions."""
    seconds = context.settings.cooldown_seconds_per_symbol
    if seconds <= 0 or context.last_trade_at_for_symbol is None:
        return None
    elapsed = (context.now - context.last_trade_at_for_symbol).total_seconds()
    if elapsed < seconds:
        return Denial(
            DenyCode.SYMBOL_COOLDOWN,
            {"elapsed_seconds": int(elapsed), "cooldown_seconds": seconds},
        )
    return None


# ---------------------------------------------------------------------------
# Today's budget
# ---------------------------------------------------------------------------


def gate_daily_limits(context: GateContext) -> Denial | None:
    settings = context.settings
    pnl = context.daily_realized_pnl_usd

    if settings.daily_sl_limit > 0 and context.daily_sl_count >= settings.daily_sl_limit:
        return Denial(
            DenyCode.DAILY_SL_LIMIT,
            {"count": context.daily_sl_count, "limit": settings.daily_sl_limit},
        )

    if settings.daily_loss_usd_limit is not None and pnl <= -settings.daily_loss_usd_limit:
        return Denial(
            DenyCode.DAILY_LOSS_LIMIT,
            {"pnl_usd": f"{pnl:.2f}", "limit_usd": str(settings.daily_loss_usd_limit)},
        )

    # Stopping on a good day is a real strategy and the client asked for it:
    # the point is to keep the profit, not to keep trading.
    if settings.daily_profit_target_usd is not None and pnl >= settings.daily_profit_target_usd:
        return Denial(
            DenyCode.DAILY_PROFIT_TARGET,
            {"pnl_usd": f"{pnl:.2f}", "target_usd": str(settings.daily_profit_target_usd)},
        )
    return None


# ---------------------------------------------------------------------------
# Exposure
# ---------------------------------------------------------------------------


def gate_exposure(context: GateContext) -> Denial | None:
    settings = context.settings

    if context.slot_occupied:
        if not settings.allow_parallel_same_symbol:
            return Denial(
                DenyCode.POSITION_ALREADY_OPEN,
                {"symbol": context.signal.symbol, "side": context.signal.side.value},
            )
        # The switch decided: a signal similar to the one holding this slot
        # opens a second position. That is the whole of what it overrides --
        # the per-symbol cap is the rule the slot rule came from, and a switch
        # that flips while the cap silently re-denies the same trade is a
        # control that reports what it did not do (the client hit exactly that
        # on 2026-09-29: "روشن کردم، باز هم رد شد"). The TOTAL cap still binds.
        if context.open_positions_total >= settings.max_open_positions:
            return Denial(
                DenyCode.MAX_OPEN_POSITIONS,
                {"open": context.open_positions_total, "limit": settings.max_open_positions},
            )
        return None
    if context.open_positions_total >= settings.max_open_positions:
        return Denial(
            DenyCode.MAX_OPEN_POSITIONS,
            {"open": context.open_positions_total, "limit": settings.max_open_positions},
        )
    if context.open_positions_for_symbol >= settings.max_open_positions_per_symbol:
        return Denial(
            DenyCode.MAX_OPEN_PER_SYMBOL,
            {
                "symbol": context.signal.symbol,
                "open": context.open_positions_for_symbol,
                "limit": settings.max_open_positions_per_symbol,
            },
        )
    return None


# ---------------------------------------------------------------------------
# After sizing
# ---------------------------------------------------------------------------


def gate_position_notional(context: GateContext, sizing: Sizing) -> Denial | None:
    settings = context.settings

    if (
        settings.max_position_notional_usd is not None
        and sizing.notional_usd > settings.max_position_notional_usd
    ):
        return Denial(
            DenyCode.MAX_POSITION_NOTIONAL,
            {
                "notional_usd": f"{sizing.notional_usd:.2f}",
                "limit_usd": str(settings.max_position_notional_usd),
            },
        )
    if settings.min_notional_usd is not None and sizing.notional_usd < settings.min_notional_usd:
        return Denial(
            DenyCode.BELOW_MIN_NOTIONAL,
            {
                "notional_usd": f"{sizing.notional_usd:.2f}",
                "minimum_usd": str(settings.min_notional_usd),
            },
        )
    return None


def gate_total_notional(context: GateContext, sizing: Sizing) -> Denial | None:
    """The portfolio cap, enforced across accounts.

    Three accounts each risking 1% of their own balance is 3% of the portfolio on
    one signal. This is the only gate that knows that, which is why it is checked
    against a total rather than per account.
    """
    cap = context.settings.max_total_notional_usd
    if cap is None:
        return None
    projected = context.open_notional_usd + sizing.notional_usd
    if projected > cap:
        return Denial(
            DenyCode.MAX_TOTAL_NOTIONAL,
            {
                "open_usd": f"{context.open_notional_usd:.2f}",
                "adding_usd": f"{sizing.notional_usd:.2f}",
                "limit_usd": str(cap),
            },
        )
    return None


# ---------------------------------------------------------------------------
# The pipelines
# ---------------------------------------------------------------------------

#: Cheapest and most global first. A denied signal should cost a comparison.
PRE_TRADE_GATES: tuple[Gate, ...] = (
    gate_kill_switch,
    gate_account,
    gate_actionable,
    gate_symbol_known,
    gate_symbol_filters,
    gate_side_filter,
    gate_confidence,
    gate_freshness,
    gate_duplicate,
    gate_trade_window,
    gate_cooldown,
    gate_daily_limits,
    gate_exposure,
)

SizedGate = Callable[[GateContext, Sizing], Denial | None]

SIZED_GATES: tuple[SizedGate, ...] = (
    gate_position_notional,
    gate_total_notional,
)


@dataclass(frozen=True, slots=True)
class GateResult:
    """The verdict, and which gate produced it."""

    denial: Denial | None = None
    #: Names of the gates that ran and passed, in order. Kept for the Mini App's
    #: dry-run screen: "it passed 12 checks and failed on the 13th" is a far
    #: better answer than a single sentence with no context.
    passed: tuple[str, ...] = field(default_factory=tuple)

    @property
    def allowed(self) -> bool:
        return self.denial is None


def run(gates: Sequence[Gate], context: GateContext) -> GateResult:
    """Run gates in order, stopping at the first denial. Fails closed.

    An exception is a denial. That is the entire point: a check that could not
    be evaluated has not passed, and the alternative -- treating an error as a
    pass -- means a database hiccup during the daily-loss check reads as "no
    loss today".
    """
    passed: list[str] = []
    for gate in gates:
        try:
            denial = gate(context)
        except Exception as exc:
            log.error(
                "gate.error",
                gate=gate.__name__,
                symbol=context.signal.symbol,
                error=f"{type(exc).__name__}: {exc}",
                exc_info=True,
            )
            return GateResult(
                denial=Denial(
                    DenyCode.GATE_ERROR,
                    {"gate": gate.__name__, "error": f"{type(exc).__name__}: {exc}"},
                ),
                passed=tuple(passed),
            )
        if denial is not None:
            return GateResult(denial=denial, passed=tuple(passed))
        passed.append(gate.__name__)
    return GateResult(passed=tuple(passed))


def evaluate_pre_trade(context: GateContext) -> GateResult:
    """Everything that can be decided before the position is sized."""
    return run(PRE_TRADE_GATES, context)


def evaluate_sized(context: GateContext, sizing: Sizing) -> GateResult:
    """The checks that need the numbers sizing produced."""
    bound: list[Gate] = [_bind(gate, sizing) for gate in SIZED_GATES]
    return run(bound, context)


def _bind(gate: SizedGate, sizing: Sizing) -> Gate:
    """Adapt a sized gate to the plain signature, keeping its name for logs."""

    def bound(context: GateContext) -> Denial | None:
        return gate(context, sizing)

    bound.__name__ = gate.__name__
    return bound
