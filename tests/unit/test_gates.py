"""Pre-trade gates.

The most important test here is the shortest:
`test_a_gate_that_raises_denies_the_trade`. Every other test checks that a rule
works; that one checks what happens when a rule *cannot be evaluated*, which is
the case the reference project got wrong -- its gates ran inside a `try` that
swallowed everything, so a database hiccup during the daily-loss check read as
"no loss today".

Each rule is also tested from both sides: the case that denies and the case that
passes. A gate that always denies would pass a one-sided test and stop the bot
trading entirely.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from src.domain.deny import DenyCode
from src.domain.enums import (
    BreakerState,
    HealthStatus,
    Language,
    Side,
    SideFilter,
    SignalType,
)
from src.domain.money import ZERO
from src.domain.risk import EntryLeg, Sizing
from src.domain.signal import EntryZone, SignalIntent
from src.exchanges.models import SymbolSpec
from src.trading.gates import (
    GateContext,
    GateSettings,
    evaluate_pre_trade,
    evaluate_sized,
    gate_account,
    gate_cooldown,
    gate_daily_limits,
    gate_exposure,
    gate_freshness,
    gate_side_filter,
    gate_symbol_filters,
    gate_trade_window,
    run,
)

pytestmark = pytest.mark.unit

SYMBOL = "BTC/USDT:USDT"
NOW = dt.datetime(2026, 8, 22, 12, 0, tzinfo=dt.UTC)

BTC = SymbolSpec(
    symbol=SYMBOL,
    exchange_symbol="BTC-USDT",
    base="BTC",
    quote="USDT",
    settle="USDT",
    tick_size=Decimal("0.1"),
    step_size=Decimal("0.0001"),
    min_qty=Decimal("0.0001"),
    min_notional=Decimal("2"),
)

SIGNAL = SignalIntent(
    symbol=SYMBOL,
    side=Side.LONG,
    entries=(EntryZone(price=Decimal(70_000)),),
    take_profits=(Decimal(72_000),),
    stop_loss=Decimal(69_000),
)


def context(*, settings: GateSettings | None = None, **overrides: object) -> GateContext:
    """A context that passes every gate, so a test changes exactly one thing."""
    values: dict[str, object] = {
        "now": NOW,
        "signal": SIGNAL,
        "settings": settings or GateSettings(timezone="UTC"),
        "market": BTC,
        "signal_received_at": NOW - dt.timedelta(seconds=5),
    }
    values.update(overrides)
    return GateContext(**values)  # type: ignore[arg-type]


def sizing(notional_usd: Decimal = Decimal(1_000)) -> Sizing:
    return Sizing(
        side=Side.LONG,
        weighted_entry=Decimal(70_000),
        stop_price=Decimal(69_000),
        stop_distance=Decimal(1_000),
        cost_buffer=ZERO,
        qty_total=Decimal("0.01"),
        legs=(EntryLeg(price=Decimal(70_000), qty=Decimal("0.01"), share_pct=Decimal(100)),),
        leverage=5,
        notional_usd=notional_usd,
        margin_usd=notional_usd / 5,
        risk_budget_usd=Decimal(100),
        projected_loss_usd=Decimal(10),
    )


# ==========================================================================
# Fail closed -- the property the whole module is built around
# ==========================================================================


def test_a_gate_that_raises_denies_the_trade() -> None:
    """A check that could not be evaluated has not passed."""

    def gate_that_breaks(_: GateContext) -> None:
        raise RuntimeError("the database went away")

    result = run([gate_that_breaks], context())

    assert not result.allowed
    assert result.denial is not None
    assert result.denial.code is DenyCode.GATE_ERROR
    assert result.denial.detail["gate"] == "gate_that_breaks"
    assert "the database went away" in result.denial.detail["error"]


def test_a_later_gate_is_not_reached_once_one_denies() -> None:
    """Ordering is a cost decision: a denied signal should not do more work."""
    reached: list[str] = []

    def denies(_: GateContext) -> object:
        reached.append("first")
        from src.domain.deny import Denial

        return Denial(DenyCode.KILL_SWITCH)

    def never_runs(_: GateContext) -> None:
        reached.append("second")
        return None

    run([denies, never_runs], context())  # type: ignore[list-item]

    assert reached == ["first"]


def test_the_result_records_which_checks_passed() -> None:
    """ "It passed 12 checks and failed on the 13th" is a far better answer."""
    result = evaluate_pre_trade(context(kill_switch_engaged=False))

    assert result.allowed
    assert "gate_kill_switch" in result.passed
    assert "gate_exposure" in result.passed


def test_a_clean_signal_passes_every_gate() -> None:
    """The other half of every test below: the rules must not deny by default."""
    result = evaluate_pre_trade(context())

    assert result.allowed, result.denial
    assert len(result.passed) == 13


# ==========================================================================
# System and account
# ==========================================================================


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("kill_switch_engaged", True, DenyCode.KILL_SWITCH),
        ("trading_enabled", False, DenyCode.TRADING_DISABLED),
        ("account_enabled", False, DenyCode.ACCOUNT_DISABLED),
    ],
)
def test_the_system_level_switches_stop_everything(
    field: str, value: object, expected: DenyCode
) -> None:
    result = evaluate_pre_trade(context(**{field: value}))

    assert result.denial is not None
    assert result.denial.code is expected


def test_a_soft_pause_expires_by_itself() -> None:
    paused = evaluate_pre_trade(context(soft_pause_until=NOW + dt.timedelta(minutes=30)))
    assert paused.denial is not None
    assert paused.denial.code is DenyCode.SOFT_PAUSED

    over = evaluate_pre_trade(context(soft_pause_until=NOW - dt.timedelta(minutes=1)))
    assert over.allowed


def test_an_open_breaker_denies_this_account_only() -> None:
    denial = gate_account(context(breaker_state=BreakerState.OPEN))

    assert denial is not None
    assert denial.code is DenyCode.BREAKER_OPEN


def test_a_degraded_account_still_trades_but_an_unknown_one_does_not() -> None:
    """Degraded means slow, not wrong. Unknown means never successfully reached."""
    assert gate_account(context(account_health=HealthStatus.DEGRADED)) is None

    for health in (HealthStatus.UNKNOWN, HealthStatus.UNHEALTHY, HealthStatus.DISABLED):
        denial = gate_account(context(account_health=health))
        assert denial is not None
        assert denial.code is DenyCode.ACCOUNT_UNHEALTHY


# ==========================================================================
# The signal
# ==========================================================================


def test_a_non_open_signal_is_not_traded_by_this_pipeline() -> None:
    closing = SignalIntent(symbol=SYMBOL, side=Side.LONG, signal_type=SignalType.CLOSE)

    result = evaluate_pre_trade(context(signal=closing))

    assert result.denial is not None
    assert result.denial.code is DenyCode.NOT_ACTIONABLE


def test_a_symbol_the_venue_does_not_list_is_refused_before_anything_costly() -> None:
    result = evaluate_pre_trade(context(market=None))

    assert result.denial is not None
    assert result.denial.code is DenyCode.UNKNOWN_SYMBOL


def test_an_empty_allow_list_means_anything_not_blocked() -> None:
    """Read as "nothing allowed", clearing the field would silently stop trading."""
    assert gate_symbol_filters(context(settings=GateSettings())) is None


def test_the_allow_and_block_lists_work() -> None:
    blocked = gate_symbol_filters(context(settings=GateSettings(block_symbols=(SYMBOL,))))
    assert blocked is not None
    assert blocked.code is DenyCode.SYMBOL_BLOCKED

    not_allowed = gate_symbol_filters(
        context(settings=GateSettings(allow_symbols=("ETH/USDT:USDT",)))
    )
    assert not_allowed is not None
    assert not_allowed.code is DenyCode.SYMBOL_NOT_ALLOWED

    allowed = gate_symbol_filters(context(settings=GateSettings(allow_symbols=(SYMBOL,))))
    assert allowed is None


def test_the_side_filter_only_blocks_the_other_direction() -> None:
    long_only = GateSettings(side_filter=SideFilter.LONG_ONLY)
    assert gate_side_filter(context(settings=long_only)) is None

    short = SignalIntent(
        symbol=SYMBOL, side=Side.SHORT, entries=(EntryZone(price=Decimal(70_000)),)
    )
    denial = gate_side_filter(context(signal=short, settings=long_only))
    assert denial is not None
    assert denial.code is DenyCode.SIDE_FILTERED


def test_a_stale_signal_is_refused() -> None:
    """A stale crypto entry is not a discount, it is a different trade."""
    denial = gate_freshness(
        context(
            signal_received_at=NOW - dt.timedelta(minutes=10),
            settings=GateSettings(max_signal_age_seconds=300, timezone="UTC"),
        )
    )

    assert denial is not None
    assert denial.code is DenyCode.SIGNAL_TOO_OLD
    assert denial.detail["age_seconds"] == 600


def test_an_expired_signal_is_refused_even_if_it_arrived_a_moment_ago() -> None:
    denial = gate_freshness(context(signal_expires_at=NOW - dt.timedelta(seconds=1)))

    assert denial is not None
    assert denial.code is DenyCode.SIGNAL_EXPIRED


def test_a_duplicate_signal_is_refused() -> None:
    result = evaluate_pre_trade(context(is_duplicate=True))

    assert result.denial is not None
    assert result.denial.code is DenyCode.DUPLICATE_SIGNAL


def test_confidence_only_gates_when_a_threshold_is_set() -> None:
    unsure = SignalIntent(
        symbol=SYMBOL,
        side=Side.LONG,
        entries=(EntryZone(price=Decimal(70_000)),),
        confidence=Decimal("0.4"),
    )

    assert evaluate_pre_trade(context(signal=unsure)).allowed

    result = evaluate_pre_trade(
        context(
            signal=unsure,
            settings=GateSettings(min_confidence=Decimal("0.7"), timezone="UTC"),
        )
    )
    assert result.denial is not None
    assert result.denial.code is DenyCode.LOW_CONFIDENCE


# ==========================================================================
# Time
# ==========================================================================


def test_the_trade_window_is_evaluated_in_the_owners_timezone() -> None:
    """12:00 UTC is 15:30 in Tehran, and the window is the owner's clock."""
    tehran_afternoon = GateSettings(
        trade_window_from=15, trade_window_to=16, timezone="Asia/Tehran"
    )
    assert gate_trade_window(context(settings=tehran_afternoon)) is None

    as_if_utc = GateSettings(trade_window_from=15, trade_window_to=16, timezone="UTC")
    denial = gate_trade_window(context(settings=as_if_utc))
    assert denial is not None
    assert denial.code is DenyCode.OUTSIDE_TRADE_WINDOW


def test_a_timezone_that_cannot_be_resolved_denies_rather_than_guessing() -> None:
    """The first draft fell back to UTC, which is how a window runs 3.5h early.

    There is no system timezone database on Windows or on a slim container
    image, so this is not a hypothetical -- it is what happens without the
    `tzdata` dependency.
    """
    result = evaluate_pre_trade(context(settings=GateSettings(timezone="Mars/Olympus_Mons")))

    assert result.denial is not None
    assert result.denial.code is DenyCode.GATE_ERROR
    assert result.denial.detail["gate"] == "gate_trade_window"


def test_a_window_that_wraps_midnight_is_handled() -> None:
    """A night session is the common case, not an invalid configuration."""
    night = GateSettings(trade_window_from=22, trade_window_to=4, timezone="UTC")

    at_23 = context(now=NOW.replace(hour=23), settings=night)
    at_2 = context(now=NOW.replace(hour=2), settings=night)
    at_12 = context(now=NOW.replace(hour=12), settings=night)

    assert gate_trade_window(at_23) is None
    assert gate_trade_window(at_2) is None
    assert gate_trade_window(at_12) is not None


def test_weekdays_can_be_restricted() -> None:
    # 2026-08-22 is a Saturday: ISO weekday 6.
    saturday_off = GateSettings(trade_days=(1, 2, 3, 4, 5), timezone="UTC")

    denial = gate_trade_window(context(settings=saturday_off))
    assert denial is not None
    assert denial.code is DenyCode.WEEKDAY_NOT_ALLOWED

    assert (
        gate_trade_window(context(settings=GateSettings(trade_days=(6,), timezone="UTC"))) is None
    )


def test_an_empty_weekday_list_means_every_day() -> None:
    assert gate_trade_window(context(settings=GateSettings(timezone="UTC"))) is None


def test_a_symbol_in_cooldown_is_refused() -> None:
    """Stops a channel re-posting one idea into three positions."""
    settings = GateSettings(cooldown_seconds_per_symbol=600, timezone="UTC")

    recent = gate_cooldown(
        context(settings=settings, last_trade_at_for_symbol=NOW - dt.timedelta(minutes=5))
    )
    assert recent is not None
    assert recent.code is DenyCode.SYMBOL_COOLDOWN

    old = gate_cooldown(
        context(settings=settings, last_trade_at_for_symbol=NOW - dt.timedelta(minutes=20))
    )
    assert old is None


def test_no_cooldown_configured_means_no_cooldown_gate() -> None:
    assert gate_cooldown(context(last_trade_at_for_symbol=NOW)) is None


# ==========================================================================
# Today's budget
# ==========================================================================


def test_the_daily_stop_loss_limit_stops_the_day() -> None:
    settings = GateSettings(daily_sl_limit=3, timezone="UTC")

    assert gate_daily_limits(context(settings=settings, daily_sl_count=2)) is None

    denial = gate_daily_limits(context(settings=settings, daily_sl_count=3))
    assert denial is not None
    assert denial.code is DenyCode.DAILY_SL_LIMIT


def test_the_daily_loss_limit_is_compared_against_a_negative_pnl() -> None:
    settings = GateSettings(daily_loss_usd_limit=Decimal(100), timezone="UTC")

    assert (
        gate_daily_limits(context(settings=settings, daily_realized_pnl_usd=Decimal(-50))) is None
    )

    denial = gate_daily_limits(context(settings=settings, daily_realized_pnl_usd=Decimal(-100)))
    assert denial is not None
    assert denial.code is DenyCode.DAILY_LOSS_LIMIT


def test_a_met_profit_target_also_stops_the_day() -> None:
    """The point is to keep the profit, not to keep trading."""
    settings = GateSettings(daily_profit_target_usd=Decimal(200), timezone="UTC")

    denial = gate_daily_limits(context(settings=settings, daily_realized_pnl_usd=Decimal(250)))
    assert denial is not None
    assert denial.code is DenyCode.DAILY_PROFIT_TARGET


def test_no_daily_limits_configured_means_no_daily_gate() -> None:
    settings = GateSettings(daily_sl_limit=0, timezone="UTC")
    assert gate_daily_limits(context(settings=settings, daily_sl_count=99)) is None


# ==========================================================================
# Exposure
# ==========================================================================


def test_an_occupied_slot_is_refused() -> None:
    """One active trade per (account, symbol, side) -- the database index agrees."""
    denial = gate_exposure(context(slot_occupied=True))

    assert denial is not None
    assert denial.code is DenyCode.POSITION_ALREADY_OPEN


def test_the_parallel_switch_trades_a_similar_signal() -> None:
    """The client's switch, 2026-09-29: a signal similar to one holding the
    slot may open a second position when the owner says so. The slot rule is
    the only thing it relaxes -- the other caps still count."""
    settings = GateSettings(
        allow_parallel_same_symbol=True,
        max_open_positions=5,
        max_open_positions_per_symbol=2,
        timezone="UTC",
    )
    denial = gate_exposure(context(settings=settings, slot_occupied=True))

    assert denial is None


def test_the_parallel_switch_overrides_the_per_symbol_cap() -> None:
    """The switch IS the per-symbol rule for the parallel case. A cap of one
    that re-denied what the switch allowed would make it a control that does
    nothing -- the client flipped it and the trade was still refused
    (2026-09-29). The total cap is what still binds here."""
    settings = GateSettings(
        allow_parallel_same_symbol=True,
        max_open_positions=5,
        max_open_positions_per_symbol=1,
        timezone="UTC",
    )
    denial = gate_exposure(
        context(settings=settings, slot_occupied=True, open_positions_for_symbol=1)
    )

    assert denial is None


def test_the_total_cap_still_binds_under_the_parallel_switch() -> None:
    settings = GateSettings(
        allow_parallel_same_symbol=True,
        max_open_positions=3,
        max_open_positions_per_symbol=1,
        timezone="UTC",
    )
    denial = gate_exposure(context(settings=settings, slot_occupied=True, open_positions_total=3))

    assert denial is not None
    assert denial.code is DenyCode.MAX_OPEN_POSITIONS


def test_the_open_position_caps_are_enforced() -> None:
    settings = GateSettings(max_open_positions=3, max_open_positions_per_symbol=1, timezone="UTC")

    total = gate_exposure(context(settings=settings, open_positions_total=3))
    assert total is not None
    assert total.code is DenyCode.MAX_OPEN_POSITIONS

    per_symbol = gate_exposure(
        context(settings=settings, open_positions_total=1, open_positions_for_symbol=1)
    )
    assert per_symbol is not None
    assert per_symbol.code is DenyCode.MAX_OPEN_PER_SYMBOL

    assert gate_exposure(context(settings=settings, open_positions_total=2)) is None


# ==========================================================================
# After sizing
# ==========================================================================


def test_a_position_larger_than_the_cap_is_refused() -> None:
    settings = GateSettings(max_position_notional_usd=Decimal(500), timezone="UTC")

    result = evaluate_sized(context(settings=settings), sizing(Decimal(1_000)))

    assert result.denial is not None
    assert result.denial.code is DenyCode.MAX_POSITION_NOTIONAL


def test_a_position_below_the_owners_own_minimum_is_refused() -> None:
    """Distinct from the venue's minimum: this one is a preference, not a rule."""
    settings = GateSettings(min_notional_usd=Decimal(50), timezone="UTC")

    result = evaluate_sized(context(settings=settings), sizing(Decimal(10)))

    assert result.denial is not None
    assert result.denial.code is DenyCode.BELOW_MIN_NOTIONAL


def test_the_portfolio_cap_counts_what_is_already_open() -> None:
    """Three accounts at 1% each is 3% of the portfolio on one signal."""
    settings = GateSettings(max_total_notional_usd=Decimal(5_000), timezone="UTC")

    fits = evaluate_sized(
        context(settings=settings, open_notional_usd=Decimal(3_000)), sizing(Decimal(1_000))
    )
    assert fits.allowed

    over = evaluate_sized(
        context(settings=settings, open_notional_usd=Decimal(4_500)), sizing(Decimal(1_000))
    )
    assert over.denial is not None
    assert over.denial.code is DenyCode.MAX_TOTAL_NOTIONAL
    assert over.denial.detail["open_usd"] == "4500.00"


def test_a_sized_gate_that_raises_also_denies() -> None:
    """The fail-closed guarantee covers both pipelines, not just the first."""
    broken = Sizing(
        side=Side.LONG,
        weighted_entry=Decimal(70_000),
        stop_price=Decimal(69_000),
        stop_distance=Decimal(1_000),
        cost_buffer=ZERO,
        qty_total=Decimal("0.01"),
        legs=(),
        leverage=5,
        notional_usd=None,  # type: ignore[arg-type]
        margin_usd=ZERO,
        risk_budget_usd=Decimal(100),
        projected_loss_usd=Decimal(10),
    )
    settings = GateSettings(max_position_notional_usd=Decimal(500), timezone="UTC")

    result = evaluate_sized(context(settings=settings), broken)

    assert result.denial is not None
    assert result.denial.code is DenyCode.GATE_ERROR


# ==========================================================================
# The catalogue
# ==========================================================================


def test_every_deny_code_has_both_labels() -> None:
    """An untranslated code in front of the owner is a bug, so it fails the build."""
    from src.domain.deny import LABELS

    for code in DenyCode:
        assert code in LABELS, f"{code.value} has no label"
        for language in (Language.FA, Language.EN):
            text = LABELS[code].get(language)
            assert text, f"{code.value} has no {language.value} label"
            assert text != code.value, f"{code.value}'s {language.value} label is just the code"


def test_a_denial_renders_in_both_languages_and_keeps_its_numbers() -> None:
    from src.domain.deny import Denial

    denial = Denial(DenyCode.DAILY_SL_LIMIT, {"count": 3, "limit": 3})

    assert denial.message(Language.EN) == "The daily stop-loss limit has been reached"
    assert "حد ضرر" in denial.message(Language.FA)
    assert "count=3" in str(denial)
