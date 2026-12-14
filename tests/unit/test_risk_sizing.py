"""Position sizing.

The first test in this file is the one the whole module exists for: a
three-entry signal and its single-entry equivalent must risk the same amount.
All three reference projects failed it, by running the risk calculation once per
entry and so risking 3% on a "1% per trade" setting.

The hypothesis tests below state the invariants that must hold for *any* inputs,
not just the ones a developer thought to try. Sizing bugs are found at the edges
-- a stop one tick away, a balance of dust, a step size larger than the position
-- and those are exactly the inputs nobody writes by hand.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import HealthCheck, assume, given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st

from src.domain.deny import DenyCode, TradeDeniedError
from src.domain.enums import InstrumentKind, LeverageMode, RiskMode, Side
from src.domain.money import ZERO
from src.domain.risk import (
    RiskSettings,
    check_margin,
    cost_buffer_for,
    resolve_leverage,
    shrink_to_margin,
    size_position,
    split_quantity,
    weights_for,
)
from src.exchanges.models import SymbolSpec

pytestmark = pytest.mark.unit

#: Real BingX BTC rules, so the numbers below are the numbers that would be sent.
BTC = SymbolSpec(
    symbol="BTC/USDT:USDT",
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

#: A market with a coarse step, where rounding actually bites.
COARSE = SymbolSpec(
    symbol="DOGE/USDT:USDT",
    exchange_symbol="DOGE-USDT",
    base="DOGE",
    quote="USDT",
    settle="USDT",
    tick_size=Decimal("0.00001"),
    step_size=Decimal("1"),
    min_qty=Decimal("1"),
    min_notional=Decimal("2"),
)

EQUITY = Decimal(10_000)


def frictionless(**overrides: object) -> RiskSettings:
    """Settings with fees and slippage off, so a test asserts one thing."""
    base: dict[str, object] = {
        "risk_mode": RiskMode.PERCENT_BALANCE,
        "risk_value": Decimal(1),
        "taker_fee_bps": ZERO,
        "slippage_bps": ZERO,
        "max_risk_pct": Decimal(100),
    }
    base.update(overrides)
    return RiskSettings(**base)  # type: ignore[arg-type]


# ==========================================================================
# The defect this module exists to prevent
# ==========================================================================


def test_three_entries_risk_exactly_what_one_entry_at_the_average_risks() -> None:
    """The permanent regression test.

    All three reference projects sized per entry, so this signal risked 3% on a
    1% setting. The account only drained on the days every entry filled -- which
    is also the day the stop is most likely to be hit.
    """
    settings = frictionless(entry_allocation=(Decimal(50), Decimal(30), Decimal(20)))

    laddered = size_position(
        settings=settings,
        side=Side.LONG,
        entry_prices=(Decimal(70_000), Decimal(69_000), Decimal(68_000)),
        stop=Decimal(66_000),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )
    # 0.5*70000 + 0.3*69000 + 0.2*68000 = 69300
    assert laddered.weighted_entry == Decimal("69300")

    single = size_position(
        settings=frictionless(entry_allocation=(Decimal(100),)),
        side=Side.LONG,
        entry_prices=(Decimal("69300"),),
        stop=Decimal(66_000),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )

    assert laddered.qty_total == single.qty_total
    assert laddered.projected_loss_usd == single.projected_loss_usd


def test_the_risk_budget_is_spent_once_however_many_entries_there_are() -> None:
    """Adding entries splits the position; it must never multiply the risk."""
    losses = []
    for count in (1, 2, 3):
        prices = tuple(Decimal(70_000) for _ in range(count))
        settings = frictionless(entry_allocation=tuple(Decimal(1) for _ in range(count)))
        sizing = size_position(
            settings=settings,
            side=Side.LONG,
            entry_prices=prices,
            stop=Decimal(69_000),
            market=BTC,
            equity=EQUITY,
            leverage=5,
        )
        losses.append(sizing.projected_loss_usd)
        assert len(sizing.legs) == count
        assert sum((leg.qty for leg in sizing.legs), ZERO) == sizing.qty_total

    assert losses[0] == losses[1] == losses[2]


def test_the_loss_at_the_stop_never_exceeds_the_budget() -> None:
    """1% of 10,000 is 100, and rounding down means slightly less, never more."""
    sizing = size_position(
        settings=frictionless(),
        side=Side.LONG,
        entry_prices=(Decimal(70_000),),
        stop=Decimal(69_300),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )

    assert sizing.risk_budget_usd == Decimal(100)
    assert sizing.projected_loss_usd <= sizing.risk_budget_usd
    assert sizing.risk_pct_of > Decimal(99), "rounding down should cost less than a step"


# ==========================================================================
# Costs
# ==========================================================================


def test_fees_and_slippage_are_budgeted_before_sizing_not_discovered_after() -> None:
    """Two taker fees, because a stopped trade pays on the way in and out."""
    entry = Decimal(70_000)
    settings = RiskSettings(taker_fee_bps=Decimal(5), slippage_bps=Decimal(20))

    # 2*5 + 20 = 30 bps of 70000
    assert cost_buffer_for(entry, settings) == Decimal("210")


def test_costs_make_the_position_smaller_not_the_loss_bigger() -> None:
    with_costs = size_position(
        settings=RiskSettings(
            risk_value=Decimal(1),
            taker_fee_bps=Decimal(5),
            slippage_bps=Decimal(20),
            max_risk_pct=Decimal(100),
        ),
        side=Side.LONG,
        entry_prices=(Decimal(70_000),),
        stop=Decimal(69_300),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )
    without = size_position(
        settings=frictionless(),
        side=Side.LONG,
        entry_prices=(Decimal(70_000),),
        stop=Decimal(69_300),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )

    assert with_costs.qty_total < without.qty_total
    assert with_costs.projected_loss_usd <= with_costs.risk_budget_usd


# ==========================================================================
# The stop
# ==========================================================================


def test_a_stop_on_the_wrong_side_of_the_entry_is_refused() -> None:
    """The parse error that costs most: a "stop" that is really a target."""
    for side, stop in ((Side.LONG, Decimal(71_000)), (Side.SHORT, Decimal(69_000))):
        with pytest.raises(TradeDeniedError) as exc:
            size_position(
                settings=frictionless(),
                side=side,
                entry_prices=(Decimal(70_000),),
                stop=stop,
                market=BTC,
                equity=EQUITY,
                leverage=5,
            )
        assert exc.value.denial.code is DenyCode.INVALID_STOP


def test_a_symbol_with_no_tick_value_is_not_a_wrong_side_stop() -> None:
    """The live MT5 XAUUSD reported tick_value 0 and sizing called it
    invalid_stop although the stop was on the right side. It is a spec problem.
    """
    metal = SymbolSpec(
        symbol="XAUUSD",
        exchange_symbol="XAUUSD.",
        base="XAU",
        quote="USD",
        settle="USD",
        tick_size=Decimal("0.01"),
        step_size=Decimal("0.01"),
        contract_size=Decimal("100"),
        tick_value=ZERO,
        instrument_kind=InstrumentKind.METAL,
        min_qty=Decimal("0.01"),
        max_qty=Decimal("100"),
    )
    with pytest.raises(TradeDeniedError) as exc:
        size_position(
            settings=frictionless(risk_mode=RiskMode.FIXED_USD, risk_value=Decimal(5)),
            side=Side.LONG,
            entry_prices=(Decimal(3600),),
            stop=Decimal(3595),
            market=metal,
            equity=Decimal("10.66"),
            leverage=100,
        )
    assert exc.value.denial.code is DenyCode.TICK_VALUE_MISSING


def test_a_stop_further_than_the_profile_allows_is_refused() -> None:
    with pytest.raises(TradeDeniedError) as exc:
        size_position(
            settings=frictionless(max_sl_distance_pct=Decimal(2)),
            side=Side.LONG,
            entry_prices=(Decimal(70_000),),
            stop=Decimal(60_000),
            market=BTC,
            equity=EQUITY,
            leverage=5,
        )
    assert exc.value.denial.code is DenyCode.STOP_TOO_WIDE
    assert "limit_pct" in exc.value.denial.detail


def test_a_stop_inside_one_tick_is_refused() -> None:
    """Not a tight stop -- a stop the venue cannot represent as distinct."""
    with pytest.raises(TradeDeniedError) as exc:
        size_position(
            settings=frictionless(),
            side=Side.LONG,
            entry_prices=(Decimal("70000.0"),),
            stop=Decimal("69999.95"),
            market=BTC,
            equity=EQUITY,
            leverage=5,
        )
    assert exc.value.denial.code is DenyCode.STOP_TOO_TIGHT


# ==========================================================================
# Splitting and dropping
# ==========================================================================


def test_a_split_never_adds_up_to_more_than_the_total() -> None:
    """Rounding every leg up is how a 1% trade becomes a 1.1% trade."""
    total = Decimal("0.0007")
    legs = split_quantity(total, weights_for((Decimal(50), Decimal(30), Decimal(20)), 3), BTC)

    assert sum(legs, ZERO) == total
    assert all(leg > ZERO for leg in legs)


def test_weights_sum_to_exactly_one() -> None:
    """Exactly, not approximately: the last is the remainder, not a division."""
    for count in range(1, 6):
        weights = weights_for((Decimal(50), Decimal(30), Decimal(20)), count)
        assert len(weights) == count
        assert sum(weights, ZERO) == Decimal(1)


def test_an_entry_whose_share_is_below_the_venue_minimum_is_dropped_not_denied() -> None:
    """ "The ladder does not fit" and "the trade does not fit" are different answers."""
    # The 5% share is deliberately *not* last: the last leg takes the remainder,
    # so a tiny share there is absorbed rather than being too small to place.
    settings = frictionless(
        risk_value=Decimal("0.05"),  # a $5 budget on a $10,000 account
        entry_allocation=(Decimal(5), Decimal("47.5"), Decimal("47.5")),
    )

    sizing = size_position(
        settings=settings,
        side=Side.LONG,
        entry_prices=(Decimal(70_000), Decimal(69_000), Decimal(68_000)),
        stop=Decimal(66_000),
        market=BTC,
        equity=EQUITY,
        leverage=5,
        reference_price=Decimal(70_100),
    )

    assert sizing.dropped_entries == (Decimal(68_000),), "the rung furthest from the market goes"
    assert len(sizing.legs) == 2
    assert all(leg.qty >= BTC.min_qty for leg in sizing.legs)
    assert sizing.projected_loss_usd <= sizing.risk_budget_usd


def test_without_a_market_price_the_last_rung_is_the_one_dropped() -> None:
    """Channels list entries nearest-first, so the tail is the far end."""
    settings = frictionless(
        risk_value=Decimal("0.05"),
        entry_allocation=(Decimal(5), Decimal("47.5"), Decimal("47.5")),
    )

    sizing = size_position(
        settings=settings,
        side=Side.LONG,
        entry_prices=(Decimal(70_000), Decimal(69_000), Decimal(68_000)),
        stop=Decimal(66_000),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )

    assert sizing.dropped_entries == (Decimal(68_000),)


def test_a_ladder_whose_average_falls_past_the_stop_is_refused() -> None:
    """A long ladder reaching far enough down crosses its own stop.

    The average is what the position is really sized against, so once it sits on
    the wrong side of the stop the trade is incoherent -- not merely wide.
    """
    with pytest.raises(TradeDeniedError) as exc:
        size_position(
            settings=frictionless(entry_allocation=(Decimal(5), Decimal("47.5"), Decimal("47.5"))),
            side=Side.LONG,
            entry_prices=(Decimal(70_000), Decimal(69_000), Decimal(60_000)),
            stop=Decimal(66_000),
            market=BTC,
            equity=EQUITY,
            leverage=5,
        )
    assert exc.value.denial.code is DenyCode.INVALID_STOP


def test_a_trade_that_cannot_meet_the_minimum_at_all_is_denied() -> None:
    with pytest.raises(TradeDeniedError) as exc:
        size_position(
            settings=frictionless(risk_value=Decimal("0.0001")),
            side=Side.LONG,
            entry_prices=(Decimal(70_000),),
            stop=Decimal(69_000),
            market=BTC,
            equity=EQUITY,
            leverage=5,
        )
    assert exc.value.denial.code is DenyCode.BELOW_MIN_NOTIONAL
    # The message needs the two numbers that make it actionable: what the
    # smallest order would risk, and what this trade was allowed to risk.
    assert "min_risk_usd" in exc.value.denial.detail
    assert "risk_budget_usd" in exc.value.denial.detail
    assert "equity" in exc.value.denial.detail


# ==========================================================================
# Modes
# ==========================================================================


def test_percent_balance_scales_with_the_account() -> None:
    small = size_position(
        settings=frictionless(),
        side=Side.LONG,
        entry_prices=(Decimal(70_000),),
        stop=Decimal(69_000),
        market=BTC,
        equity=Decimal(1_000),
        leverage=5,
    )
    large = size_position(
        settings=frictionless(),
        side=Side.LONG,
        entry_prices=(Decimal(70_000),),
        stop=Decimal(69_000),
        market=BTC,
        equity=Decimal(10_000),
        leverage=5,
    )

    assert small.risk_budget_usd == Decimal(10)
    assert large.risk_budget_usd == Decimal(100)
    assert large.qty_total > small.qty_total


def test_fixed_usd_ignores_the_account_size() -> None:
    sizing = size_position(
        settings=frictionless(risk_mode=RiskMode.FIXED_USD, risk_value=Decimal(50)),
        side=Side.LONG,
        entry_prices=(Decimal(70_000),),
        stop=Decimal(69_000),
        market=BTC,
        equity=Decimal(500_000),
        leverage=5,
    )
    assert sizing.risk_budget_usd == Decimal(50)


def test_sizing_by_notional_still_has_its_implied_risk_checked() -> None:
    """The correct place for that check.

    Sizing by notional while ignoring the stop is precisely the defect this
    project exists not to repeat, so FIXED_QTY gets its risk measured
    afterwards and refused if it is over the profile's ceiling.
    """
    with pytest.raises(TradeDeniedError) as exc:
        size_position(
            settings=RiskSettings(
                risk_mode=RiskMode.FIXED_QTY,
                risk_value=Decimal(1),  # one whole BTC
                max_risk_pct=Decimal(3),
                max_sl_distance_pct=Decimal(20),
            ),
            side=Side.LONG,
            entry_prices=(Decimal(70_000),),
            stop=Decimal(63_000),
            market=BTC,
            equity=EQUITY,
            leverage=5,
        )
    assert exc.value.denial.code is DenyCode.RISK_EXCEEDED
    assert "limit_pct" in exc.value.denial.detail


def test_an_empty_account_is_refused_before_any_arithmetic() -> None:
    with pytest.raises(TradeDeniedError) as exc:
        size_position(
            settings=frictionless(),
            side=Side.LONG,
            entry_prices=(Decimal(70_000),),
            stop=Decimal(69_000),
            market=BTC,
            equity=ZERO,
            leverage=5,
        )
    assert exc.value.denial.code is DenyCode.NO_BALANCE


# ==========================================================================
# Leverage
# ==========================================================================


def test_the_signals_leverage_is_capped_by_the_profile() -> None:
    settings = RiskSettings(leverage_mode=LeverageMode.FROM_SIGNAL_CAPPED, max_leverage=20)
    assert resolve_leverage(settings, 50) == 20
    assert resolve_leverage(settings, 10) == 10


def test_a_fixed_profile_ignores_what_the_signal_asked_for() -> None:
    settings = RiskSettings(leverage_mode=LeverageMode.FIXED, leverage=5, max_leverage=20)
    assert resolve_leverage(settings, 50) == 5


def test_the_venues_own_ceiling_always_wins() -> None:
    """Otherwise every order is rejected, and we find out one round trip at a time."""
    settings = RiskSettings(leverage_mode=LeverageMode.FROM_SIGNAL, max_leverage=100)
    assert resolve_leverage(settings, 75, market_max=20) == 20


def test_leverage_is_never_below_one() -> None:
    settings = RiskSettings(leverage_mode=LeverageMode.FROM_SIGNAL, max_leverage=20)
    assert resolve_leverage(settings, 0) == 1


# ==========================================================================
# Margin
# ==========================================================================


def test_a_trade_the_account_cannot_afford_is_refused() -> None:
    sizing = size_position(
        settings=frictionless(),
        side=Side.LONG,
        entry_prices=(Decimal(70_000),),
        stop=Decimal(69_000),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )

    with pytest.raises(TradeDeniedError) as exc:
        check_margin(sizing, frictionless(), free_margin=Decimal(1))
    assert exc.value.denial.code is DenyCode.INSUFFICIENT_MARGIN


def test_one_trade_may_not_swallow_the_whole_free_balance() -> None:
    """A system that fans one signal out to several accounts finds this out late."""
    sizing = size_position(
        settings=frictionless(),
        side=Side.LONG,
        entry_prices=(Decimal(70_000),),
        stop=Decimal(69_000),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )
    just_enough = sizing.margin_usd

    with pytest.raises(TradeDeniedError):
        check_margin(sizing, frictionless(max_margin_utilization_pct=Decimal(50)), just_enough)

    check_margin(sizing, frictionless(max_margin_utilization_pct=Decimal(100)), just_enough)


def test_shrinking_keeps_the_split_and_lowers_the_risk() -> None:
    settings = frictionless(max_margin_utilization_pct=Decimal(50))
    sizing = size_position(
        settings=settings,
        side=Side.LONG,
        entry_prices=(Decimal(70_000), Decimal(69_000)),
        stop=Decimal(66_000),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )

    shrunk = shrink_to_margin(sizing, settings, free_margin=sizing.margin_usd, market=BTC)

    assert shrunk.qty_total < sizing.qty_total
    assert len(shrunk.legs) == len(sizing.legs)
    assert sum((leg.qty for leg in shrunk.legs), ZERO) == shrunk.qty_total
    assert shrunk.projected_loss_usd < sizing.projected_loss_usd


def test_shrinking_drops_rungs_rather_than_emitting_a_zero_quantity_leg() -> None:
    """A smaller total means fewer rungs, not the same number of smaller ones.

    `size_position` already knew this -- it drops the rung furthest from the
    market and re-splits until every leg clears the venue floor. `shrink_to_margin`
    checked only that the *total* cleared it, then divided by the original
    50/30/20, so a three-entry ladder squeezed hard enough came back as
    0.0001 / 0 / 0.0002. The venue's minimum is per order, so a zero leg is an
    order that gets refused on a signal that passed every gate.
    """
    settings = frictionless(
        max_margin_utilization_pct=Decimal(100),
        entry_allocation=(Decimal(50), Decimal(30), Decimal(20)),
        max_entries=3,
    )
    sizing = size_position(
        settings=settings,
        side=Side.LONG,
        entry_prices=(Decimal(70_000), Decimal(69_500), Decimal(69_000)),
        stop=Decimal(68_000),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )
    assert len(sizing.legs) == 3

    # 5.5 USDT of margin buys 0.0003 BTC -- above the 0.0001 floor in total, and
    # below it on the middle rung once 50/30/20 is applied.
    shrunk = shrink_to_margin(sizing, settings, free_margin=Decimal("5.5"), market=BTC)

    floor = Decimal("0.0001")
    assert all(leg.qty >= floor for leg in shrunk.legs), (
        f"every leg must clear the venue minimum: {[str(leg.qty) for leg in shrunk.legs]}"
    )
    assert len(shrunk.legs) < 3, "the rung that could not be funded is dropped, not zeroed"
    assert sum((leg.qty for leg in shrunk.legs), ZERO) == shrunk.qty_total
    assert shrunk.dropped_entries, "and the owner is told which rung went"


def test_a_shrunk_ladder_still_shares_out_the_whole_position() -> None:
    """Dropping a rung renormalises the rest. Weights that no longer sum to one
    would spend less than the margin allows and leave the total unmatched."""
    settings = frictionless(
        max_margin_utilization_pct=Decimal(100),
        entry_allocation=(Decimal(50), Decimal(30), Decimal(20)),
        max_entries=3,
    )
    sizing = size_position(
        settings=settings,
        side=Side.LONG,
        entry_prices=(Decimal(70_000), Decimal(69_500), Decimal(69_000)),
        stop=Decimal(68_000),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )
    shrunk = shrink_to_margin(sizing, settings, free_margin=Decimal("5.5"), market=BTC)

    assert sum((leg.share_pct for leg in shrunk.legs), ZERO) == Decimal(100)


def test_shrinking_below_the_venue_minimum_is_a_denial_not_a_dust_order() -> None:
    settings = frictionless(max_margin_utilization_pct=Decimal(50))
    sizing = size_position(
        settings=settings,
        side=Side.LONG,
        entry_prices=(Decimal(70_000),),
        stop=Decimal(69_000),
        market=BTC,
        equity=EQUITY,
        leverage=5,
    )

    with pytest.raises(TradeDeniedError) as exc:
        shrink_to_margin(sizing, settings, free_margin=Decimal("0.01"), market=BTC)
    assert exc.value.denial.code is DenyCode.INSUFFICIENT_MARGIN


# ==========================================================================
# Properties -- true for any inputs, not just the ones we thought of
# ==========================================================================

prices = st.decimals(min_value=Decimal("100"), max_value=Decimal("100000"), places=1)
budgets = st.decimals(min_value=Decimal("50"), max_value=Decimal("5000"), places=2)


@given(
    entry=prices,
    drop_pct=st.decimals(min_value=Decimal("0.5"), max_value=Decimal("9")),
    budget=budgets,
)
@hyp_settings(max_examples=200, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_the_loss_at_the_stop_is_never_more_than_the_budget(
    entry: Decimal, drop_pct: Decimal, budget: Decimal
) -> None:
    """The single invariant that matters. Any entry, any stop, any budget."""
    stop = (entry * (Decimal(100) - drop_pct) / Decimal(100)).quantize(Decimal("0.1"))
    assume(stop > ZERO)
    assume(entry - stop >= BTC.tick_size)

    try:
        sizing = size_position(
            settings=frictionless(risk_mode=RiskMode.FIXED_USD, risk_value=budget),
            side=Side.LONG,
            entry_prices=(entry,),
            stop=stop,
            market=BTC,
            equity=Decimal(1_000_000),
            leverage=5,
        )
    except TradeDeniedError:
        return  # a refusal is always a safe answer

    assert sizing.projected_loss_usd <= sizing.risk_budget_usd


@given(
    entry=prices,
    drop_pct=st.decimals(min_value=Decimal("0.5"), max_value=Decimal("9")),
    count=st.integers(min_value=1, max_value=5),
)
@hyp_settings(max_examples=200, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_the_legs_always_add_up_to_the_total(entry: Decimal, drop_pct: Decimal, count: int) -> None:
    """A ladder that sums to more than the total is over-risked by the difference."""
    stop = (entry * (Decimal(100) - drop_pct) / Decimal(100)).quantize(Decimal("0.1"))
    assume(stop > ZERO)
    assume(entry - stop >= BTC.tick_size)

    try:
        sizing = size_position(
            settings=frictionless(
                risk_mode=RiskMode.FIXED_USD,
                risk_value=Decimal(500),
                entry_allocation=tuple(Decimal(1) for _ in range(count)),
            ),
            side=Side.LONG,
            entry_prices=tuple(entry for _ in range(count)),
            stop=stop,
            market=BTC,
            equity=Decimal(1_000_000),
            leverage=5,
        )
    except TradeDeniedError:
        return

    assert sum((leg.qty for leg in sizing.legs), ZERO) == sizing.qty_total
    assert all(leg.qty > ZERO for leg in sizing.legs)


@given(step=st.sampled_from([Decimal("1"), Decimal("0.1"), Decimal("0.001"), Decimal("0.0001")]))
@hyp_settings(max_examples=50, suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_quantities_always_land_on_the_venues_step_grid(step: Decimal) -> None:
    market = SymbolSpec(
        symbol="X/USDT:USDT",
        exchange_symbol="X-USDT",
        base="X",
        quote="USDT",
        settle="USDT",
        tick_size=Decimal("0.01"),
        step_size=step,
        min_qty=step,
        min_notional=Decimal("2"),
    )
    sizing = size_position(
        settings=frictionless(risk_mode=RiskMode.FIXED_USD, risk_value=Decimal(500)),
        side=Side.LONG,
        entry_prices=(Decimal(100),),
        stop=Decimal(98),
        market=market,
        equity=Decimal(1_000_000),
        leverage=5,
    )

    assert sizing.qty_total % step == ZERO
    for leg in sizing.legs:
        assert leg.qty % step == ZERO


def test_a_coarse_step_market_still_sizes_and_still_under_risks() -> None:
    """Where the step is 1 whole unit, rounding down is most of the size."""
    sizing = size_position(
        settings=frictionless(risk_mode=RiskMode.FIXED_USD, risk_value=Decimal(20)),
        side=Side.SHORT,
        entry_prices=(Decimal("0.4"),),
        stop=Decimal("0.41"),
        market=COARSE,
        equity=EQUITY,
        leverage=5,
    )

    assert sizing.qty_total % Decimal(1) == ZERO
    assert sizing.projected_loss_usd <= Decimal(20)
