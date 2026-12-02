"""Decimal arithmetic and the direction table.

The table is the point. Within one long trade the entry rounds down, the stop
rounds up and the target rounds down -- three prices, two directions, none of
which follows from "round conservatively". Getting the stop wrong silently
widens the risk on every single trade, which is what the reference project did
by reaching for `ROUND_DOWN`.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.domain.enums import Side
from src.domain.money import (
    ZERO,
    PriceKind,
    RoundDir,
    bps_of,
    clamp,
    percent_of,
    quantize_to_step,
    ratio_to_pct,
    rounding_for,
    strip_exponent,
)

pytestmark = pytest.mark.unit


# ==========================================================================
# The direction table
# ==========================================================================


@pytest.mark.parametrize(
    ("kind", "side", "expected"),
    [
        (PriceKind.ENTRY, Side.LONG, RoundDir.DOWN),
        (PriceKind.ENTRY, Side.SHORT, RoundDir.UP),
        (PriceKind.STOP, Side.LONG, RoundDir.UP),
        (PriceKind.STOP, Side.SHORT, RoundDir.DOWN),
        (PriceKind.TAKE_PROFIT, Side.LONG, RoundDir.DOWN),
        (PriceKind.TAKE_PROFIT, Side.SHORT, RoundDir.UP),
    ],
)
def test_every_price_rounds_toward_safety(kind: PriceKind, side: Side, expected: RoundDir) -> None:
    assert rounding_for(kind, side) == expected


def test_a_longs_stop_never_widens_when_it_is_rounded() -> None:
    """The expensive one. Rounding a long's stop down adds risk on every trade."""
    entry = Decimal("70000")
    raw_stop = Decimal("68999.97")
    tick = Decimal("0.1")

    rounded = quantize_to_step(raw_stop, tick, rounding_for(PriceKind.STOP, Side.LONG))

    assert rounded >= raw_stop, "up means closer to the entry, so the loss is smaller"
    assert entry - rounded <= entry - raw_stop


def test_a_shorts_stop_also_moves_toward_the_entry() -> None:
    entry = Decimal("70000")
    raw_stop = Decimal("71000.07")

    rounded = quantize_to_step(raw_stop, Decimal("0.1"), rounding_for(PriceKind.STOP, Side.SHORT))

    assert rounded <= raw_stop
    assert rounded - entry <= raw_stop - entry


def test_the_three_prices_of_one_long_trade_do_not_round_the_same_way() -> None:
    """The sentence that makes the table necessary rather than a rule of thumb."""
    directions = {
        rounding_for(PriceKind.ENTRY, Side.LONG),
        rounding_for(PriceKind.STOP, Side.LONG),
        rounding_for(PriceKind.TAKE_PROFIT, Side.LONG),
    }
    assert directions == {RoundDir.DOWN, RoundDir.UP}


# ==========================================================================
# Snapping to the grid
# ==========================================================================


def test_values_land_on_a_multiple_of_the_step() -> None:
    assert quantize_to_step(Decimal("72286.07"), Decimal("0.1"), RoundDir.DOWN) == Decimal("72286")
    assert quantize_to_step(Decimal("72286.07"), Decimal("0.1"), RoundDir.UP) == Decimal("72286.1")
    assert quantize_to_step(Decimal("0.000149"), Decimal("0.0001"), RoundDir.DOWN) == Decimal(
        "0.0001"
    )


def test_ceiling_and_floor_are_used_not_the_magnitude_based_pair() -> None:
    """ROUND_UP means away from zero, which is wrong half the time for prices."""
    negative = Decimal("-1.05")

    assert quantize_to_step(negative, Decimal("0.1"), RoundDir.UP) == Decimal("-1")
    assert quantize_to_step(negative, Decimal("0.1"), RoundDir.DOWN) == Decimal("-1.1")


def test_a_venue_with_no_grid_leaves_the_value_alone() -> None:
    """Inventing a grid is what made the reference project's numbers wrong."""
    assert quantize_to_step(Decimal("1.23456"), ZERO, RoundDir.DOWN) == Decimal("1.23456")


def test_rounding_directions_invert() -> None:
    assert RoundDir.UP.inverse is RoundDir.DOWN
    assert RoundDir.DOWN.inverse is RoundDir.UP
    assert RoundDir.NEAREST.inverse is RoundDir.NEAREST


# ==========================================================================
# How a number reads
# ==========================================================================


def test_a_round_price_never_comes_back_in_scientific_notation() -> None:
    """`Decimal.normalize` turns 70000.0 into 7E+4.

    Same number, wrong string -- and the string is what reaches the API payload,
    the notification and the Mini App. Caught by reading the simulator's own
    output, where every price above 10,000 was printed as an exponent.
    """
    assert str(quantize_to_step(Decimal("70000.04"), Decimal("0.1"), RoundDir.DOWN)) == "70000"
    assert str(strip_exponent(Decimal("1000000.000"))) == "1000000"
    assert str(strip_exponent(Decimal("80000"))) == "80000"


def test_trailing_zeros_are_still_stripped() -> None:
    assert str(strip_exponent(Decimal("0.50000"))) == "0.5"
    assert str(strip_exponent(Decimal("0.000100"))) == "0.0001"


# ==========================================================================
# Percentages
# ==========================================================================


def test_a_percentage_is_written_as_it_is_spoken() -> None:
    assert percent_of(Decimal(1000), Decimal("2.5")) == Decimal(25)


def test_basis_points_are_ten_thousandths() -> None:
    assert bps_of(Decimal(70_000), Decimal(30)) == Decimal(210)


def test_a_ratio_of_nothing_is_zero_not_an_exception() -> None:
    """A division by zero inside a gate must deny, not crash the worker."""
    assert ratio_to_pct(Decimal(10), ZERO) == ZERO
    assert ratio_to_pct(Decimal(25), Decimal(50)) == Decimal(50)


def test_clamp_keeps_a_value_inside_its_bounds() -> None:
    assert clamp(Decimal(5), Decimal(1), Decimal(10)) == Decimal(5)
    assert clamp(Decimal(0), Decimal(1), Decimal(10)) == Decimal(1)
    assert clamp(Decimal(99), Decimal(1), Decimal(10)) == Decimal(10)
