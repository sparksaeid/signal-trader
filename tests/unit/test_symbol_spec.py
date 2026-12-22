"""Rounding and validation, using the real numbers BingX returned.

The BTC figures below came from ``scripts/exchange_smoke.py`` against BingX's
demo environment, not from imagination. That matters for one case in particular:
BingX's ``min_notional`` is 2 USDT while its ``min_qty`` of 0.0001 BTC is worth
about 7 USDT, so the quantity floor binds. A test written against invented
numbers would very likely have missed that ordering.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.domain.enums import InstrumentKind
from src.domain.money import notional as domain_notional
from src.exchanges.errors import MinNotionalError, SymbolNotSupportedError
from src.exchanges.models import RoundDir, SymbolSpec, quantize_to_step

pytestmark = pytest.mark.unit

D = Decimal

#: BingX BTC/USDT:USDT, as reported on 2026-08-20.
BTC = SymbolSpec(
    symbol="BTC/USDT:USDT",
    exchange_symbol="BTC-USDT",
    base="BTC",
    quote="USDT",
    settle="USDT",
    tick_size=D("0.1"),
    step_size=D("0.0001"),
    contract_size=D("1"),
    min_qty=D("0.0001"),
    min_notional=D("2"),
    max_leverage=None,
)

LAST = D("72286.0")


# --------------------------------------------------------------------------
# quantize
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "direction", "expected"),
    [
        ("72286.04", RoundDir.DOWN, "72286"),
        ("72286.04", RoundDir.UP, "72286.1"),
        ("72286.04", RoundDir.NEAREST, "72286"),
        ("72286.06", RoundDir.NEAREST, "72286.1"),
        # Already on the grid: rounding must not move it in either direction.
        ("72286.1", RoundDir.UP, "72286.1"),
        ("72286.1", RoundDir.DOWN, "72286.1"),
    ],
)
def test_quantize_snaps_to_the_tick(value: str, direction: RoundDir, expected: str) -> None:
    assert quantize_to_step(D(value), D("0.1"), direction) == D(expected)


def test_up_and_down_are_directional_not_magnitude_based() -> None:
    """The distinction that matters for a stop-loss.

    Python's ROUND_UP means "away from zero", which for a negative value moves it
    down. Prices are positive here, but the rounding mode is shared with signed
    arithmetic elsewhere, and getting this wrong is precisely how a reference
    project widened a long's stop while believing it was tightening it.
    """
    assert quantize_to_step(D("-1.04"), D("0.1"), RoundDir.UP) == D("-1")
    assert quantize_to_step(D("-1.04"), D("0.1"), RoundDir.DOWN) == D("-1.1")


def test_a_zero_step_leaves_the_value_alone() -> None:
    """A venue that reports no tick size must not cause a division by zero."""
    assert quantize_to_step(D("123.456"), D(0), RoundDir.UP) == D("123.456")


# --------------------------------------------------------------------------
# rounding through the spec
# --------------------------------------------------------------------------


def test_amount_rounds_down_by_default() -> None:
    """Rounding a quantity up would spend more than the risk budget allowed."""
    assert BTC.round_amount(D("0.00019")) == D("0.0001")


def test_price_rounds_to_nearest_by_default() -> None:
    assert BTC.round_price(D("72286.04")) == D("72286")


def test_rounding_is_exact_with_no_float_artifacts() -> None:
    """0.1 is not representable in binary. The result must still be exactly 0.3."""
    assert BTC.round_price(D("0.3"), RoundDir.NEAREST) == D("0.3")
    assert str(BTC.round_amount(D("0.0003"), RoundDir.NEAREST)) == "0.0003"


# --------------------------------------------------------------------------
# the minimum that actually binds
# --------------------------------------------------------------------------


def test_the_quantity_floor_binds_on_btc_not_the_notional() -> None:
    """The finding from the live smoke test.

    min_notional is 2 USDT, which at 72286 would be 0.0000277 BTC -- but min_qty
    is 0.0001 BTC. Checking only the notional, as the reference did, produces an
    order the venue rejects.
    """
    smallest = BTC.min_tradable_amount(LAST)
    assert smallest == D("0.0001")
    assert BTC.notional(LAST, smallest) > D("7")


def test_the_notional_floor_binds_when_it_is_the_larger_one() -> None:
    """The mirror case, so the rule is genuinely max() and not a hardcoded pick."""
    cheap = SymbolSpec(
        symbol="DOGE/USDT:USDT",
        exchange_symbol="DOGE-USDT",
        base="DOGE",
        quote="USDT",
        settle="USDT",
        tick_size=D("0.00001"),
        step_size=D("1"),
        min_qty=D("1"),
        min_notional=D("5"),
    )
    # 1 DOGE at 0.10 is 0.10 USDT, far below the 5 USDT notional floor.
    assert cheap.min_tradable_amount(D("0.10")) == D("50")


def test_the_minimum_is_itself_on_the_step_grid() -> None:
    """Rounded UP: a minimum rounded down would be below the minimum."""
    spec = SymbolSpec(
        symbol="X/USDT:USDT",
        exchange_symbol="X",
        base="X",
        quote="USDT",
        settle="USDT",
        tick_size=D("0.01"),
        step_size=D("0.1"),
        min_notional=D("5"),
    )
    smallest = spec.min_tradable_amount(D("3"))  # 1.666... -> must land on 1.7
    assert smallest == D("1.7")
    assert spec.notional(D("3"), smallest) >= D("5")


def test_contract_size_is_applied_to_the_notional() -> None:
    """A venue quoting in contracts of 10 coins needs a tenth of the quantity.

    Ignoring contractSize is how the reference sent a coin quantity where
    contracts were expected -- wrong by exactly this factor, silently.
    """
    spec = SymbolSpec(
        symbol="Y/USDT:USDT",
        exchange_symbol="Y",
        base="Y",
        quote="USDT",
        settle="USDT",
        tick_size=D("0.01"),
        step_size=D("1"),
        contract_size=D("10"),
        min_notional=D("100"),
    )
    assert spec.notional(D("2"), D("5")) == D("100")
    assert spec.min_tradable_amount(D("2")) == D("5")


# --------------------------------------------------------------------------
# validation
# --------------------------------------------------------------------------


def test_a_realistic_order_passes() -> None:
    BTC.validate(price=LAST, amount=D("0.001"))


def test_below_the_quantity_minimum_is_rejected() -> None:
    with pytest.raises(MinNotionalError, match="below the minimum"):
        BTC.validate(price=LAST, amount=D("0.00001"))


def test_mt5_tick_value_converts_a_non_usd_quote_to_account_currency() -> None:
    """A JPY-quoted broker symbol must not be valued as if its quote were USD.

    The live GBPJPY ping reported tick_value 0.61865492047191 per 0.001 tick for
    one lot. 0.01 lot at 206.88 is about 1,280 USD, not 206,880 USD; using the
    raw quote price as USD required 2,068.80 USD of margin at 1:100.
    """
    spec = SymbolSpec(
        symbol="GBPJPY",
        exchange_symbol="GBPJPY.",
        base="GBP",
        quote="JPY",
        settle="USD",
        tick_size=D("0.001"),
        step_size=D("0.01"),
        contract_size=D("100000"),
        tick_value=D("0.5"),
        instrument_kind=InstrumentKind.FOREX,
    )
    expected = D("1000")  # 200 * 0.01 * (0.5 / 0.001)
    assert spec.notional(D("200"), D("0.01")) == expected
    assert domain_notional(spec, D("200"), D("0.01")) == expected


def test_below_the_notional_minimum_is_rejected() -> None:
    spec = SymbolSpec(
        symbol="Z/USDT:USDT",
        exchange_symbol="Z",
        base="Z",
        quote="USDT",
        settle="USDT",
        tick_size=D("0.01"),
        step_size=D("0.01"),
        min_qty=D("0.01"),
        min_notional=D("10"),
    )
    with pytest.raises(MinNotionalError, match="notional"):
        spec.validate(price=D("1"), amount=D("1"))


def test_a_zero_or_negative_amount_is_rejected() -> None:
    for amount in (D(0), D("-1")):
        with pytest.raises(MinNotionalError):
            BTC.validate(price=LAST, amount=amount)


def test_an_inactive_symbol_is_rejected_before_anything_else() -> None:
    delisted = SymbolSpec(
        symbol="OLD/USDT:USDT",
        exchange_symbol="OLD",
        base="OLD",
        quote="USDT",
        settle="USDT",
        tick_size=D("0.01"),
        step_size=D("0.01"),
        is_active=False,
    )
    with pytest.raises(SymbolNotSupportedError):
        delisted.validate(price=D("1"), amount=D("1"))


def test_the_smallest_tradable_amount_always_validates() -> None:
    """The two methods must agree: what min_tradable_amount returns must pass.

    They are computed differently -- one derives a floor, the other checks
    against the raw limits -- so this is a real consistency check rather than a
    tautology.
    """
    for price in (D("72286"), D("0.1"), D("3"), D("1000")):
        BTC.validate(price=price, amount=BTC.min_tradable_amount(price))
