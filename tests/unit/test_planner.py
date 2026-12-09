"""The whole phase-3 decision, end to end and without touching anything.

This is phase 3's exit criterion: one signal in, and either every order that
would be placed -- exact price, exact quantity -- or a reason it will not be.

The plan is also what phase 5's executor will call. There is deliberately no
second sizing path, so "what the simulator showed" and "what was traded" cannot
drift apart.
"""

from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal

import pytest

from src.domain.deny import DenyCode
from src.domain.enums import (
    EntryMode,
    InstrumentKind,
    Language,
    OnInsufficientMargin,
    RiskMode,
    Side,
    SideFilter,
)
from src.domain.money import ZERO
from src.domain.risk import RiskSettings
from src.domain.signal import EntryZone, SignalIntent
from src.exchanges.models import SymbolSpec
from src.trading.gates import GateContext, GateSettings
from src.trading.planner import plan_trade

pytestmark = pytest.mark.unit

SYMBOL = "BTC/USDT:USDT"
NOW = dt.datetime(2026, 8, 22, 12, 0, tzinfo=dt.UTC)
MARK = Decimal(70_000)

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
    max_leverage=125,
)

EURUSD = SymbolSpec(
    symbol="EURUSD",
    exchange_symbol="EURUSD",
    base="EUR",
    quote="USD",
    settle="USD",
    tick_size=Decimal("0.00001"),
    step_size=Decimal("0.01"),
    min_qty=Decimal("0.01"),
    contract_size=Decimal("100000"),
    tick_value=Decimal("1"),
    instrument_kind=InstrumentKind.FOREX,
    pip_size=Decimal("0.0001"),
)


def signal(**overrides: object) -> SignalIntent:
    values: dict[str, object] = {
        "symbol": SYMBOL,
        "side": Side.LONG,
        "entries": (EntryZone(price=Decimal(70_000)),),
        "take_profits": (Decimal(72_000), Decimal(75_000), Decimal(80_000)),
        "stop_loss": Decimal(69_000),
    }
    values.update(overrides)
    return SignalIntent(**values)  # type: ignore[arg-type]


def risk(**overrides: object) -> RiskSettings:
    values: dict[str, object] = {
        "risk_mode": RiskMode.PERCENT_BALANCE,
        "risk_value": Decimal(1),
        "taker_fee_bps": ZERO,
        "slippage_bps": ZERO,
        "max_risk_pct": Decimal(100),
        "max_margin_utilization_pct": Decimal(100),
    }
    values.update(overrides)
    return RiskSettings(**values)  # type: ignore[arg-type]


def gate_context(sig: SignalIntent, **overrides: object) -> GateContext:
    values: dict[str, object] = {
        "now": NOW,
        "signal": sig,
        "settings": GateSettings(timezone="UTC"),
        "market": BTC,
        "signal_received_at": NOW - dt.timedelta(seconds=5),
    }
    values.update(overrides)
    return GateContext(**values)  # type: ignore[arg-type]


def plan(sig: SignalIntent | None = None, **overrides: object):
    sig = sig or signal()
    values: dict[str, object] = {
        "signal": sig,
        "risk": risk(),
        "context": gate_context(sig),
        "market": BTC,
        "equity": Decimal(10_000),
        "free_margin": Decimal(10_000),
        "reference_price": MARK,
        "market_max_leverage": 125,
    }
    values.update(overrides)
    return plan_trade(**values)  # type: ignore[arg-type]


# ==========================================================================
# The happy path -- exit criterion
# ==========================================================================


def test_a_clean_signal_produces_every_order_that_would_be_placed() -> None:
    result = plan()

    assert result.allowed, result.denial
    assert result.plan is not None
    built = result.plan

    assert built.symbol == SYMBOL
    assert built.side is Side.LONG
    assert built.sizing.weighted_entry == Decimal(70_000)
    assert built.stop_price == Decimal(69_000)
    assert built.sizing.risk_budget_usd == Decimal(100)
    assert built.sizing.projected_loss_usd <= Decimal(100)

    # One entry, three targets, and the ladder closes the whole position.
    assert built.entry_count == 1
    assert len(built.targets) == 3
    assert sum((leg.qty for leg in built.targets), ZERO) == built.sizing.qty_total
    assert [leg.price for leg in built.targets] == [
        Decimal(72_000),
        Decimal(75_000),
        Decimal(80_000),
    ]


def test_the_plan_reports_the_margin_the_trade_would_hold() -> None:
    result = plan(risk=risk(), market_max_leverage=125)

    assert result.plan is not None
    sizing = result.plan.sizing
    assert sizing.margin_usd == sizing.notional_usd / Decimal(sizing.leverage)


def test_a_laddered_signal_splits_into_the_profiles_allocation() -> None:
    result = plan(
        signal(
            entries=(
                EntryZone(price=Decimal(70_000)),
                EntryZone(price=Decimal(69_000)),
                EntryZone(price=Decimal(68_000)),
            )
        ),
        risk=risk(entry_mode=EntryMode.LADDER),
    )

    assert result.plan is not None
    legs = result.plan.sizing.legs
    assert len(legs) == 3
    assert [leg.price for leg in legs] == [Decimal(70_000), Decimal(69_000), Decimal(68_000)]
    assert sum((leg.qty for leg in legs), ZERO) == result.plan.sizing.qty_total
    # 50/30/20, and the risk is still one budget.
    assert result.plan.sizing.projected_loss_usd <= Decimal(100)


def test_first_only_is_the_default_and_ignores_the_rest_of_the_ladder() -> None:
    result = plan(
        signal(
            entries=(
                EntryZone(price=Decimal(70_000)),
                EntryZone(price=Decimal(69_000)),
            )
        )
    )

    assert result.plan is not None
    assert result.plan.entry_count == 1
    assert result.plan.sizing.weighted_entry == Decimal(70_000)


def test_an_entry_zone_collapses_to_its_conservative_edge() -> None:
    """The low for a long: the price the channel actually promised."""
    result = plan(signal(entries=(EntryZone(price=Decimal(69_500), price_hi=Decimal(70_500)),)))

    assert result.plan is not None
    assert result.plan.sizing.weighted_entry == Decimal(69_500)


def test_a_short_plan_runs_the_other_way() -> None:
    result = plan(
        signal(
            side=Side.SHORT,
            entries=(EntryZone(price=Decimal(70_000)),),
            take_profits=(Decimal(68_000), Decimal(65_000)),
            stop_loss=Decimal(71_000),
        )
    )

    assert result.allowed, result.denial
    assert result.plan is not None
    assert result.plan.stop_price == Decimal(71_000)
    assert [leg.price for leg in result.plan.targets] == [Decimal(68_000), Decimal(65_000)]


# ==========================================================================
# Refusals
# ==========================================================================


def test_a_gate_denial_stops_the_plan_before_any_sizing() -> None:
    result = plan(context=gate_context(signal(), kill_switch_engaged=True))

    assert not result.allowed
    assert result.denial is not None
    assert result.denial.code is DenyCode.KILL_SWITCH
    assert result.plan is None


def test_a_sizing_denial_is_reported_with_the_gates_that_had_already_passed() -> None:
    """ "It got through every check and then would not fit" is the useful story."""
    result = plan(signal(stop_loss=Decimal(71_000)))  # stop above a long's entry

    assert result.denial is not None
    assert result.denial.code is DenyCode.INVALID_STOP
    assert len(result.gates_passed) == 13


def test_a_notional_cap_denies_after_the_position_has_been_sized() -> None:
    sig = signal()
    result = plan(
        sig,
        context=gate_context(
            sig,
            settings=GateSettings(timezone="UTC", max_position_notional_usd=Decimal(100)),
        ),
    )

    assert result.denial is not None
    assert result.denial.code is DenyCode.MAX_POSITION_NOTIONAL


def test_a_refusal_speaks_both_languages() -> None:
    result = plan(context=gate_context(signal(), kill_switch_engaged=True))

    assert result.message(Language.EN) == "The kill switch is engaged"
    assert "توقف اضطراری" in result.message(Language.FA)


def test_a_side_filtered_signal_never_reaches_sizing() -> None:
    sig = signal(side=Side.SHORT, take_profits=(Decimal(68_000),), stop_loss=Decimal(71_000))
    result = plan(
        sig,
        context=gate_context(
            sig, settings=GateSettings(timezone="UTC", side_filter=SideFilter.LONG_ONLY)
        ),
    )

    assert result.denial is not None
    assert result.denial.code is DenyCode.SIDE_FILTERED


# ==========================================================================
# Warnings -- the things worth saying that are not refusals
# ==========================================================================


def test_a_capped_leverage_is_reported_not_silently_applied() -> None:
    result = plan(signal(leverage=100), risk=risk(max_leverage=20))

    assert result.plan is not None
    assert result.plan.sizing.leverage == 20
    assert any("capped from 100x to 20x" in w for w in result.plan.warnings)


def test_a_missing_stop_falls_back_and_says_so() -> None:
    result = plan(signal(stop_loss=None), risk=risk(default_sl_pct=Decimal(2)))

    assert result.plan is not None
    assert result.plan.stop_price == Decimal(68_600)  # 2% below the 70,000 mark
    assert any("no stop in the signal" in w for w in result.plan.warnings)


def test_a_missing_take_profit_uses_the_profile_default() -> None:
    result = plan(signal(take_profits=()))

    assert result.allowed, result.denial
    assert result.plan is not None
    assert [leg.price for leg in result.plan.targets] == [Decimal(72_100)]  # 3% above
    assert any("using the profile's default 3%" in w for w in result.plan.warnings)


def test_a_missing_take_profit_with_no_default_runs_to_the_stop() -> None:
    """A runner to the stop is a valid trade; a silent one is not."""
    result = plan(
        signal(take_profits=()),
        risk=risk(default_tp_pct=ZERO, default_tp_pips=ZERO),
    )

    assert result.allowed
    assert result.plan is not None
    assert result.plan.targets == ()
    assert any("no default" in w for w in result.plan.warnings)


def test_a_broker_default_is_in_pips_not_percent() -> None:
    sig = signal(
        symbol="EURUSD",
        entries=(),
        stop_loss=None,
        take_profits=(),
        market_entry=True,
    )
    result = plan(
        sig,
        risk=risk(default_sl_pips=Decimal(20), default_tp_pips=Decimal(40)),
        market=EURUSD,
        reference_price=Decimal("1.10000"),
        context=gate_context(sig, market=EURUSD),
    )

    assert result.plan is not None, result.denial
    assert result.plan.stop_price == Decimal("1.09800")  # 20 pips below
    assert [leg.price for leg in result.plan.targets] == [Decimal("1.10400")]  # 40 above
    assert any("20 pips" in w for w in result.plan.warnings)
    assert any("40 pips" in w for w in result.plan.warnings)


def test_a_position_shrunk_to_fit_the_margin_says_so() -> None:
    result = plan(
        risk=risk(
            max_margin_utilization_pct=Decimal(50),
            on_insufficient_margin=OnInsufficientMargin.SHRINK,
        ),
        free_margin=Decimal(100),
    )

    assert result.allowed, result.denial
    assert result.plan is not None
    assert any("size reduced" in w for w in result.plan.warnings)


def test_deny_on_insufficient_margin_refuses_instead_of_shrinking() -> None:
    result = plan(
        risk=risk(on_insufficient_margin=OnInsufficientMargin.DENY),
        free_margin=Decimal(10),
    )

    assert result.denial is not None
    assert result.denial.code is DenyCode.INSUFFICIENT_MARGIN


# ==========================================================================
# The serialised form
# ==========================================================================


def test_the_plan_serialises_without_a_single_float() -> None:
    """A price round-tripped through a JSON float is a price the venue rejects."""
    result = plan()
    assert result.plan is not None

    payload = result.plan.as_dict()
    text = json.dumps(payload)
    restored = json.loads(text)

    def walk(node: object) -> None:
        if isinstance(node, float):
            raise AssertionError(f"a float reached the payload: {node}")
        if isinstance(node, dict):
            for value in node.values():
                walk(value)
        if isinstance(node, list):
            for value in node:
                walk(value)

    walk(restored)
    assert Decimal(restored["stop_price"]) == Decimal(69_000)
    assert len(restored["entries"]) == 1
    assert len(restored["targets"]) == 3
    assert restored["gates_passed"]


# ==========================================================================
# Trimming a signal to the owner's ladder
# ==========================================================================


def test_the_targets_kept_are_the_nearest_ones_not_the_first_ones_typed() -> None:
    """A signal with more targets than the owner configured is trimmed to the
    ones that will be *reached* first, not to the ones the channel happened to
    type first.

    `order_targets` exists because "channels do occasionally list them out of
    order" -- its own docstring. But the planner sliced `signal.take_profits`
    before anything sorted it, so on a channel that posts 80k/72k/75k a
    two-rung profile kept 80k and 72k, and the ladder became 72k/80k. The
    owner's second rung is then 8,000 away instead of 3,000: the position holds
    a larger share far longer than the rules they set say it should.
    """
    out_of_order = signal(take_profits=(Decimal(80_000), Decimal(72_000), Decimal(75_000)))
    result = plan(out_of_order, risk=risk(tp_count=2, tp_shares=(Decimal(50), Decimal(50))))

    assert result.plan is not None, result.denial
    prices = [leg.price for leg in result.plan.targets]
    assert prices == [Decimal(72_000), Decimal(75_000)], (
        "the two nearest targets, in the order they are reached"
    )


def test_trimming_is_unaffected_when_the_channel_lists_them_in_order() -> None:
    """The ordinary case, so the fix cannot be a no-op that only reorders."""
    result = plan(risk=risk(tp_count=2, tp_shares=(Decimal(50), Decimal(50))))
    assert result.plan is not None, result.denial
    assert [leg.price for leg in result.plan.targets] == [Decimal(72_000), Decimal(75_000)]


# ==========================================================================
# Market entries
# ==========================================================================


class TestAMarketEntry:
    """ "📊MARKET : 11.33", "Entry: market", "Entry: MARKET - 0.1405".

    The most common refusal of the client's first week, and every one of them
    read "the signal carries no entry price": the parser knew the signal said
    *market* and nothing downstream was told. A market signal enters now, at
    the market, sized from where the market is.
    """

    def test_it_is_sized_at_the_market_with_no_written_price(self) -> None:
        result = plan(signal(entries=(), market_entry=True))

        assert result.plan is not None, result.denial
        assert [leg.price for leg in result.plan.sizing.legs] == [MARK]

    def test_a_written_price_is_a_reference_not_an_order_price(self) -> None:
        # "MARKET : 70,050" with the market at 70,000: entered at 70,000.
        result = plan(signal(entries=(EntryZone(price=Decimal(70_050)),), market_entry=True))

        assert result.plan is not None, result.denial
        assert [leg.price for leg in result.plan.sizing.legs] == [MARK]

    def test_a_ladder_on_a_market_signal_is_one_order(self) -> None:
        # "Entry range : Market + 2407": the market leg is the trade.
        ladder = (EntryZone(price=Decimal(70_000)), EntryZone(price=Decimal(69_500)))
        result = plan(
            signal(entries=ladder, market_entry=True),
            risk=risk(entry_mode=EntryMode.LADDER, max_entries=3),
        )

        assert result.plan is not None, result.denial
        assert len(result.plan.sizing.legs) == 1

    def test_a_market_that_ran_away_is_refused(self) -> None:
        # Written at 68,000, market at 70,000: 2.9% worse than the channel's price.
        result = plan(signal(entries=(EntryZone(price=Decimal(68_000)),), market_entry=True))

        assert result.denial is not None
        assert result.denial.code is DenyCode.PRICE_MOVED
        assert result.denial.detail["why"] == "drift"

    def test_a_better_price_is_not_a_reason_to_refuse(self) -> None:
        # Written at 71,000 for a long, market at 70,000: cheaper than asked.
        result = plan(signal(entries=(EntryZone(price=Decimal(71_000)),), market_entry=True))

        assert result.plan is not None, result.denial

    def test_a_market_already_through_the_stop_is_refused(self) -> None:
        result = plan(signal(entries=(), stop_loss=Decimal(70_500), market_entry=True))

        assert result.denial is not None
        assert result.denial.code is DenyCode.PRICE_MOVED
        assert result.denial.detail["why"] == "past_stop"

    def test_a_market_beyond_the_first_target_keeps_the_rest(self) -> None:
        """TP1 is behind the entry; TP2 is still ahead. Take the trade for TP2.

        Refusing the whole signal because the first rung was reached was the
        barrier the owner asked to disable on 2026-12-09.
        """
        result = plan(
            signal(
                entries=(),
                take_profits=(Decimal(69_900), Decimal(75_000)),
                stop_loss=Decimal(65_000),
                market_entry=True,
            )
        )

        assert result.plan is not None, result.denial
        assert [leg.price for leg in result.plan.targets] == [Decimal(75_000)]
        assert any("already reached" in warning for warning in result.plan.warnings)

    def test_a_market_past_every_target_is_refused_by_default(self) -> None:
        result = plan(
            signal(
                entries=(),
                take_profits=(Decimal(69_000), Decimal(68_000)),
                stop_loss=Decimal(65_000),
                market_entry=True,
            )
        )

        assert result.denial is not None
        assert result.denial.code is DenyCode.PRICE_MOVED
        assert result.denial.detail["why"] == "all_targets_passed"

    def test_a_profile_can_allow_a_stop_only_entry_after_every_target(self) -> None:
        result = plan(
            signal(
                entries=(),
                take_profits=(Decimal(69_000), Decimal(68_000)),
                stop_loss=Decimal(65_000),
                market_entry=True,
            ),
            risk=risk(enter_without_target=True),
        )

        assert result.plan is not None, result.denial
        assert result.plan.targets == ()
        assert any("every target" in warning for warning in result.plan.warnings)

    def test_a_signal_with_no_take_profit_is_still_a_stop_only_trade(self) -> None:
        # The option is about rungs that were passed, not a channel that never
        # gave a target at all. With no default target configured either, the
        # position runs to its stop.
        result = plan(
            signal(take_profits=(), market_entry=True),
            risk=risk(default_tp_pct=ZERO, default_tp_pips=ZERO),
        )

        assert result.plan is not None, result.denial
        assert result.plan.targets == ()
        assert any("carries no take-profit" in warning for warning in result.plan.warnings)

    def test_a_short_keeps_the_targets_below_a_market_that_passed_one(self) -> None:
        result = plan(
            signal(
                side=Side.SHORT,
                entries=(),
                take_profits=(Decimal(72_000), Decimal(65_000)),
                stop_loss=Decimal(74_000),
                market_entry=True,
            )
        )

        assert result.plan is not None, result.denial
        assert [leg.price for leg in result.plan.targets] == [Decimal(65_000)]

    def test_a_short_runs_the_other_way(self) -> None:
        # Written at 72,000 for a short, market at 70,000: the market ran down.
        result = plan(
            signal(
                side=Side.SHORT,
                entries=(EntryZone(price=Decimal(72_000)),),
                take_profits=(Decimal(65_000),),
                stop_loss=Decimal(74_000),
                market_entry=True,
            )
        )

        assert result.denial is not None
        assert result.denial.code is DenyCode.PRICE_MOVED

    def test_a_written_price_that_is_a_typo_is_not_drift(self) -> None:
        # "MARKET : 700" for a coin at 70,000 is a lost digit, not a market
        # that ran away; the stop and targets decide.
        result = plan(signal(entries=(EntryZone(price=Decimal(700)),), market_entry=True))

        assert result.plan is not None, result.denial

    def test_without_the_flag_no_price_is_still_no_trade(self) -> None:
        result = plan(signal(entries=()))

        assert result.denial is not None
        assert result.denial.code is DenyCode.NO_ENTRIES

    def test_a_zero_live_price_is_not_a_missing_entry(self) -> None:
        """The signal wrote an entry; the venue failed to quote.

        On 2026-12-07 the gold signal ``SELL NOW Entry 3788`` was denied as
        "no entry price" because the broker's first tick for a just-selected
        symbol is ``(0, 0, 0)``. The two facts need two codes: one sends the
        owner to the channel, the other to the bridge.
        """
        result = plan(signal(market_entry=True), reference_price=ZERO)

        assert result.denial is not None
        assert result.denial.code is DenyCode.NO_MARKET_PRICE
