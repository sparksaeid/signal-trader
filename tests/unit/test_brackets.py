"""The take-profit ladder and the trailing rules.

Two properties carry this file. The ladder must close **exactly** the filled
quantity -- not more, which the venue rejects or which flips the position, and
not less, which strands dust the trade can never close out of. And a trailed
stop must only ever move toward profit, whatever a rule proposes.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.db.models.risk_profile import DEFAULT_TRAILING_RULES
from src.domain.brackets import (
    StopMove,
    TrailingContext,
    build_ladder,
    evaluate_trailing,
    improves,
    order_targets,
    rung_beyond_entry,
    trigger_passed,
    validate_targets,
)
from src.domain.deny import DenyCode, TradeDeniedError
from src.domain.enums import LegKind, Side
from src.domain.money import ZERO
from src.exchanges.models import SymbolSpec

pytestmark = pytest.mark.unit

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
)

SHARES = (Decimal(50), Decimal(30), Decimal(20))


# ==========================================================================
# Ordering and validation
# ==========================================================================


def test_targets_are_sorted_into_the_order_they_will_be_reached() -> None:
    """Channels do list them out of order, and then the shares land wrong."""
    scrambled = (Decimal(75_000), Decimal(72_000), Decimal(80_000))

    assert order_targets(scrambled, Side.LONG) == (
        Decimal(72_000),
        Decimal(75_000),
        Decimal(80_000),
    )
    assert order_targets(scrambled, Side.SHORT) == (
        Decimal(80_000),
        Decimal(75_000),
        Decimal(72_000),
    )


def test_a_target_on_the_wrong_side_of_the_entry_is_refused() -> None:
    """A "target" below a long's entry is a loss dressed as a gain."""
    with pytest.raises(TradeDeniedError) as exc:
        validate_targets((Decimal(69_000),), Side.LONG, entry=Decimal(70_000), stop=Decimal(68_000))
    assert exc.value.denial.code is DenyCode.TARGETS_INCONSISTENT


def test_a_short_ladder_must_run_downwards() -> None:
    validate_targets((Decimal(69_000),), Side.SHORT, Decimal(70_000), Decimal(71_000))

    with pytest.raises(TradeDeniedError):
        validate_targets((Decimal(71_000),), Side.SHORT, Decimal(70_000), Decimal(71_000))


# ==========================================================================
# The ladder
# ==========================================================================


def test_the_ladder_closes_exactly_the_filled_quantity() -> None:
    """Not more -- the venue rejects it. Not less -- the remainder is stranded."""
    filled = Decimal("0.0037")

    legs = build_ladder(
        filled_qty=filled,
        targets=(Decimal(72_000), Decimal(75_000), Decimal(80_000)),
        shares_pct=SHARES,
        side=Side.LONG,
        market=BTC,
    )

    assert len(legs) == 3
    assert sum((leg.qty for leg in legs), ZERO) == filled
    assert [leg.index for leg in legs] == [1, 2, 3]
    assert legs[0].price == Decimal(72_000), "the nearest target is rung one"


def test_the_ladder_is_sized_from_what_actually_filled() -> None:
    """A half-filled entry gets a half-sized ladder, not a full-sized one."""
    full = build_ladder(
        filled_qty=Decimal("0.0040"),
        targets=(Decimal(72_000), Decimal(75_000)),
        shares_pct=SHARES,
        side=Side.LONG,
        market=BTC,
    )
    half = build_ladder(
        filled_qty=Decimal("0.0020"),
        targets=(Decimal(72_000), Decimal(75_000)),
        shares_pct=SHARES,
        side=Side.LONG,
        market=BTC,
    )

    assert sum((leg.qty for leg in full), ZERO) == Decimal("0.0040")
    assert sum((leg.qty for leg in half), ZERO) == Decimal("0.0020")


def test_nothing_filled_means_no_ladder() -> None:
    assert (
        build_ladder(
            filled_qty=ZERO,
            targets=(Decimal(72_000),),
            shares_pct=SHARES,
            side=Side.LONG,
            market=BTC,
        )
        == ()
    )


def test_shares_are_renormalised_when_the_signal_has_fewer_targets() -> None:
    """A 50/30/20 profile against a two-target signal must still close 100%."""
    filled = Decimal("0.0100")

    legs = build_ladder(
        filled_qty=filled,
        targets=(Decimal(72_000), Decimal(75_000)),
        shares_pct=SHARES,
        side=Side.LONG,
        market=BTC,
    )

    assert len(legs) == 2
    assert sum((leg.qty for leg in legs), ZERO) == filled
    assert sum((leg.share_pct for leg in legs), ZERO) == Decimal(100)


def test_a_fourth_target_does_not_add_a_fourth_rung() -> None:
    """This test used to assert the opposite, and the opposite was wrong.

    It pinned the old behaviour -- extend the shares to cover whatever the
    signal offered -- which gave the extra rungs a filler share of one. Against
    a three-rung profile a four-target signal closed 99% at the first three and
    left a rung of about one percent, usually below the venue's minimum size.

    The ladder belongs to the owner. They said three rungs; three is what a
    signal gets, however many targets it lists.
    """
    filled = Decimal("0.0100")

    legs = build_ladder(
        filled_qty=filled,
        targets=(Decimal(72_000), Decimal(75_000), Decimal(80_000), Decimal(85_000)),
        shares_pct=SHARES,
        side=Side.LONG,
        market=BTC,
    )

    assert len(legs) == len(SHARES)
    assert Decimal(85_000) not in [leg.price for leg in legs], "the surplus target is dropped"
    assert sum((leg.qty for leg in legs), ZERO) == filled


def test_targets_that_round_onto_the_same_tick_are_merged() -> None:
    """Two rungs at one price is two reduce-only legs racing for one quantity."""
    legs = build_ladder(
        filled_qty=Decimal("0.0100"),
        targets=(Decimal("72000.02"), Decimal("72000.04"), Decimal(80_000)),
        shares_pct=SHARES,
        side=Side.LONG,
        market=BTC,
    )

    assert len(legs) == 2
    assert sum((leg.qty for leg in legs), ZERO) == Decimal("0.0100")


def test_a_short_ladder_rounds_its_targets_the_other_way() -> None:
    """A short's take-profit rounds up: toward the entry, so it fills."""
    legs = build_ladder(
        filled_qty=Decimal("0.0100"),
        targets=(Decimal("68000.07"),),
        shares_pct=(Decimal(100),),
        side=Side.SHORT,
        market=BTC,
    )

    assert legs[0].price == Decimal("68000.1")


# ==========================================================================
# A trigger the market has already crossed
# ==========================================================================

#: Trade 568, the run that found the bug: an ETC short whose take-profit at
#: 8.034 was refused every sweep for hours because the price had already gone
#: through it before the bracket was placed. These are its numbers.
RUB = Decimal("8.034")
PASSED_MARK = Decimal("7.97")  # between rung one and rung two, the way it sat


def test_a_short_trigger_below_the_current_price_is_valid() -> None:
    """The ordinary case: the rung is still ahead of the market."""
    assert not trigger_passed(Side.SHORT, LegKind.TP, RUB, Decimal("8.04"))
    assert not trigger_passed(Side.SHORT, LegKind.TP, RUB, Decimal("8.10"))


def test_a_short_trigger_the_market_has_reached_is_passed() -> None:
    """BingX 110414: 'Take Profit price should be lower than the current price'."""
    assert trigger_passed(Side.SHORT, LegKind.TP, RUB, PASSED_MARK)
    # Inclusive: mark exactly on the trigger is also refused, never restable.
    assert trigger_passed(Side.SHORT, LegKind.TP, RUB, RUB)


def test_a_long_trigger_the_market_has_reached_is_passed_the_other_way() -> None:
    """A long's rung is refused when the price is already at or past it."""
    long_rung = Decimal(72_000)
    assert not trigger_passed(Side.LONG, LegKind.TP, long_rung, Decimal(71_900))
    assert not trigger_passed(Side.LONG, LegKind.TP, long_rung, Decimal(71_000))
    assert trigger_passed(Side.LONG, LegKind.TP, long_rung, Decimal(72_100))
    assert trigger_passed(Side.LONG, LegKind.TP, long_rung, long_rung)


def test_a_stop_passed_flips_with_the_kind_not_the_side() -> None:
    """A stop sits on the opposite side of the market from a target.

    A short's stop rests *above* the price and is refused only when the price
    has climbed through it -- at that instant BingX would say it should be
    higher than the current price. A short's take-profit rests *below*. The
    predicate has to know which one it is carrying.
    """
    short_stop = Decimal("8.329")
    assert not trigger_passed(Side.SHORT, LegKind.SL, short_stop, Decimal("8.0"))
    assert trigger_passed(Side.SHORT, LegKind.SL, short_stop, Decimal("8.5"))
    long_stop = Decimal(69_000)
    assert not trigger_passed(Side.LONG, LegKind.SL, long_stop, Decimal(69_500))
    assert trigger_passed(Side.LONG, LegKind.SL, long_stop, Decimal(68_500))


# ==========================================================================
# A rung the *fill* left behind
# ==========================================================================


def test_a_rung_beyond_the_entry_is_a_target() -> None:
    """Trade 568's shape: a short's rung below its fill is a real target."""
    assert rung_beyond_entry(Side.SHORT, Decimal("8.034"), Decimal("8.145"))
    assert rung_beyond_entry(Side.LONG, Decimal(74_000), Decimal(72_000))


def test_a_rung_on_the_loss_side_of_the_fill_is_not_a_target() -> None:
    """The chased entry: the fill outran the plan, the rung is behind it.

    Coming from the closer's expiry chase: the owner said take profit at
    65000, the fill landed at 72000, and the rung is now 7000 *under* the
    price the position opened at. Booking it would close, instantly and at a
    loss, a trade the owner was told is open.
    """
    assert not rung_beyond_entry(Side.LONG, Decimal(65_000), Decimal(72_000))
    assert not rung_beyond_entry(Side.SHORT, Decimal(75_000), Decimal(71_000))


def test_a_rung_exactly_on_the_entry_is_not_taken_for_the_owner() -> None:
    """A break-even rung is not a green light to flatten the position."""
    assert not rung_beyond_entry(Side.LONG, Decimal(72_000), Decimal(72_000))
    assert not rung_beyond_entry(Side.SHORT, Decimal("8.145"), Decimal("8.145"))


def test_a_rung_with_no_entry_price_yet_is_never_taken() -> None:
    """Nothing has filled; there is nothing to judge a rung against."""
    assert not rung_beyond_entry(Side.LONG, Decimal(72_000), None)


def test_a_ladder_too_small_to_split_still_closes_everything() -> None:
    """At the venue minimum, the rungs collapse rather than leaving dust."""
    filled = Decimal("0.0001")

    legs = build_ladder(
        filled_qty=filled,
        targets=(Decimal(72_000), Decimal(75_000), Decimal(80_000)),
        shares_pct=SHARES,
        side=Side.LONG,
        market=BTC,
    )

    assert sum((leg.qty for leg in legs), ZERO) == filled
    assert all(leg.qty > ZERO for leg in legs)


# ==========================================================================
# Trailing -- the safety property first
# ==========================================================================


def test_a_stop_only_ever_moves_toward_profit() -> None:
    assert improves(Side.LONG, Decimal(68_000), Decimal(69_000))
    assert not improves(Side.LONG, Decimal(68_000), Decimal(67_000))
    assert improves(Side.SHORT, Decimal(72_000), Decimal(71_000))
    assert not improves(Side.SHORT, Decimal(72_000), Decimal(73_000))


def context(**overrides: object) -> TrailingContext:
    values: dict[str, object] = {
        "side": Side.LONG,
        "entry_price": Decimal(70_000),
        "current_stop": Decimal(68_000),
        "tp_index": 1,
        "target_prices": (Decimal(72_000), Decimal(75_000), Decimal(80_000)),
        "market": BTC,
    }
    values.update(overrides)
    return TrailingContext(**values)  # type: ignore[arg-type]


def test_the_client_approved_rules_move_the_stop_to_entry_on_the_first_target() -> None:
    """The MT5 behaviour the client already signed off on, as data not code."""
    move, problems = evaluate_trailing(DEFAULT_TRAILING_RULES, context(tp_index=1))

    assert problems == []
    assert move is not None
    assert move.new_stop == Decimal(70_000)
    assert move.reason == "tp1:sl_to_entry"


def test_the_second_target_moves_the_stop_to_the_first() -> None:
    move, problems = evaluate_trailing(
        DEFAULT_TRAILING_RULES, context(tp_index=2, current_stop=Decimal(70_000))
    )

    assert problems == []
    assert move is not None
    assert move.new_stop == Decimal(72_000)
    assert move.reason == "tp2:sl_to_tp1"


def test_the_second_rule_does_not_fire_on_a_two_target_signal() -> None:
    """``min_tp_count`` is why: with two targets, TP1 is the remaining target.

    Moving the stop there would close the position at the price it is already
    trying to reach.
    """
    move, problems = evaluate_trailing(
        DEFAULT_TRAILING_RULES,
        context(
            tp_index=2,
            current_stop=Decimal(70_000),
            target_prices=(Decimal(72_000), Decimal(75_000)),
        ),
    )

    assert problems == []
    assert move is None


def test_a_rule_that_would_widen_the_stop_is_not_taken() -> None:
    """The guard that makes a bad rule harmless rather than expensive."""
    rules = [{"on": "tp", "index": 1, "action": "sl_to_entry"}]

    move, problems = evaluate_trailing(rules, context(current_stop=Decimal(71_000)))

    assert problems == []
    assert move is None, "the stop is already above the entry; entry would be a step back"


def test_the_best_move_wins_when_several_rules_fire() -> None:
    rules = [
        {"on": "tp", "index": 1, "action": "sl_to_entry"},
        {"on": "tp", "index": 1, "action": "sl_to_tp", "tp_index": 1},
    ]

    move, _ = evaluate_trailing(rules, context(tp_index=1))

    assert move is not None
    assert move.new_stop == Decimal(72_000), "TP1 beats entry for a long"


def test_an_offset_nudges_the_stop_past_break_even() -> None:
    """A break-even stop stops being break-even once fees are counted."""
    rules = [{"on": "tp", "index": 1, "action": "sl_to_entry", "offset_pct": "0.1"}]

    move, _ = evaluate_trailing(rules, context())

    assert move is not None
    assert move.new_stop == Decimal("70070")


def test_a_short_trails_downwards() -> None:
    rules = [{"on": "tp", "index": 1, "action": "sl_to_entry"}]

    move, _ = evaluate_trailing(
        rules,
        context(
            side=Side.SHORT,
            entry_price=Decimal(70_000),
            current_stop=Decimal(72_000),
            target_prices=(Decimal(68_000), Decimal(65_000)),
        ),
    )

    assert move is not None
    assert move.new_stop == Decimal(70_000)


# ==========================================================================
# Trailing -- malformed rules
# ==========================================================================


@pytest.mark.parametrize(
    "rule",
    [
        {"on": "tp", "index": 1, "action": "teleport_the_stop"},
        {"on": "tp", "index": 1, "action": "sl_to_tp", "tp_index": 9},
        {"on": "tp", "index": 1, "action": "sl_to_tp"},
        {"on": "tp", "action": "sl_to_entry"},
        {"on": "tp", "index": 1, "action": "sl_to_entry", "offset_pct": "not a number"},
    ],
)
def test_a_malformed_rule_is_reported_not_guessed_at(rule: dict[str, object]) -> None:
    """A misread trailing rule moves a real stop, so it must never be improvised."""
    move, problems = evaluate_trailing([rule], context())

    assert move is None
    assert len(problems) == 1
    assert "rule[0]" in problems[0]


def test_one_broken_rule_does_not_stop_a_good_one() -> None:
    """A profile with a typo must still manage the position it already has."""
    rules = [
        {"on": "tp", "index": 1, "action": "nonsense"},
        {"on": "tp", "index": 1, "action": "sl_to_entry"},
    ]

    move, problems = evaluate_trailing(rules, context())

    assert len(problems) == 1
    assert move == StopMove(new_stop=Decimal(70_000), reason="tp1:sl_to_entry")


def test_rules_for_other_events_are_simply_skipped() -> None:
    rules = [{"on": "time", "index": 1, "action": "sl_to_entry"}]

    move, problems = evaluate_trailing(rules, context())

    assert move is None
    assert problems == []


def test_no_rules_means_no_move() -> None:
    assert evaluate_trailing([], context()) == (None, [])


def test_a_signal_with_more_targets_than_shares_uses_only_the_ones_configured() -> None:
    """The ladder is the owner's, not the channel's.

    A channel posting five targets against a three-rung profile used to get five
    rungs: the extras were given a filler share of one, so the position closed
    98% at the first three and left two rungs of under a percent each -- sized
    below what most venues accept, and nobody had asked for them.

    Now the surplus targets are dropped. Three rungs, the owner's shares, and
    the position fully closed at the target they chose to close it at.
    """
    filled = Decimal("0.0037")

    legs = build_ladder(
        filled_qty=filled,
        targets=(
            Decimal(72_000),
            Decimal(75_000),
            Decimal(80_000),
            Decimal(85_000),
            Decimal(90_000),
        ),
        shares_pct=SHARES,
        side=Side.LONG,
        market=BTC,
    )

    assert len(legs) == len(SHARES), "one rung per configured share, no more"
    assert [leg.price for leg in legs] == [
        Decimal(72_000),
        Decimal(75_000),
        Decimal(80_000),
    ], "the nearest targets are kept; the far ones are the ones dropped"
    assert sum((leg.qty for leg in legs), ZERO) == filled, (
        "dropping targets must not strand quantity -- the last rung takes the rest"
    )


def test_a_signal_with_fewer_targets_still_closes_the_whole_position() -> None:
    """The other direction, which is the common one and is unchanged.

    Two targets against three shares scales 40/35/25 up to roughly 53/47 rather
    than closing 75% and leaving a quarter of the position open with no order
    left to close it.
    """
    filled = Decimal("0.0040")

    legs = build_ladder(
        filled_qty=filled,
        targets=(Decimal(72_000), Decimal(75_000)),
        shares_pct=SHARES,
        side=Side.LONG,
        market=BTC,
    )

    assert len(legs) == 2
    assert sum((leg.qty for leg in legs), ZERO) == filled
    assert legs[0].share_pct > Decimal(50), "the first share is scaled up, not left at 40"
