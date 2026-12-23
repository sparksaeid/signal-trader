"""Choosing the order type for an entry price.

One rule, from the Binance reference: an entry order must not fill at a price
the signal did not describe. Every branch is checked from both sides, because
getting the comparison backwards is invisible until a breakout signal opens at
market and the stop distance is a tenth of what was sized for.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.domain.enums import EntryOrderType, OrderSide, OrderType, Side
from src.trading.entries import (
    closing_order_side,
    opening_order_side,
    shape_entry,
)

pytestmark = pytest.mark.unit

MARK = Decimal(100)


def shape(side: Side, entry: str, **kwargs: object):
    return shape_entry(
        side=side,
        entry_price=Decimal(entry),
        mark_price=MARK,
        **kwargs,  # type: ignore[arg-type]
    )


class TestBreakouts:
    def test_a_long_above_the_market_is_a_stop_entry(self) -> None:
        """ "Long at 105" while the market is 100 is a breakout, not a discount.

        Sent as a limit it would fill instantly at 100 -- a nominally better
        price, and a different trade: the position opens now rather than on the
        break, and the stop that was sized against a 105 entry is suddenly far
        closer to the real one.
        """
        found = shape(Side.LONG, "105")
        assert found.order_type is OrderType.STOP_MARKET
        assert found.trigger_price == Decimal(105)
        assert found.price is None

    def test_a_short_below_the_market_is_a_stop_entry(self) -> None:
        found = shape(Side.SHORT, "95")
        assert found.order_type is OrderType.STOP_MARKET
        assert found.trigger_price == Decimal(95)


class TestResting:
    def test_a_long_below_the_market_rests_as_a_limit(self) -> None:
        found = shape(Side.LONG, "95")
        assert found.order_type is OrderType.LIMIT
        assert found.price == Decimal(95)
        assert found.trigger_price is None

    def test_a_short_above_the_market_rests_as_a_limit(self) -> None:
        found = shape(Side.SHORT, "105")
        assert found.order_type is OrderType.LIMIT
        assert found.price == Decimal(105)

    @pytest.mark.parametrize("side", list(Side))
    def test_an_entry_exactly_at_the_market_is_a_limit(self, side: Side) -> None:
        """A limit at the touch either fills at the price asked for or rests as a
        maker. A trigger sitting exactly on the mark is a round trip that buys
        nothing."""
        assert shape(side, "100").order_type is OrderType.LIMIT


class TestPreference:
    def test_a_market_profile_overrides_the_comparison(self) -> None:
        """An owner who asked to be filled now has asked to be filled now."""
        for side in Side:
            for entry in ("95", "100", "105"):
                found = shape(side, entry, preference=EntryOrderType.MARKET)
                assert found.order_type is OrderType.MARKET
                assert found.price is None
                assert found.is_immediate

    def test_limit_then_market_is_carried_on_the_shape(self) -> None:
        """The expiry sweeper needs to know without resolving the settings chain
        a second time -- and a second resolution is a second chance to differ."""
        found = shape(Side.LONG, "95", preference=EntryOrderType.LIMIT_THEN_MARKET)
        assert found.order_type is OrderType.LIMIT
        assert found.market_on_expiry is True
        assert shape(Side.LONG, "95").market_on_expiry is False

    def test_limit_then_market_survives_becoming_a_breakout(self) -> None:
        found = shape(Side.LONG, "105", preference=EntryOrderType.LIMIT_THEN_MARKET)
        assert found.order_type is OrderType.STOP_MARKET
        assert found.market_on_expiry is True


class TestVenueMinimumDistance:
    def test_a_limit_too_close_to_market_is_sent_at_market(self) -> None:
        """EURUSD limit 1.06900 against 1.06902 with a 5-point broker minimum
        was rejected 10015 Invalid price; it is effectively at-market."""
        found = shape_entry(
            side=Side.LONG,
            entry_price=Decimal("1.06900"),
            mark_price=Decimal("1.06902"),
            min_stop_distance=Decimal("0.00005"),
        )
        assert found.order_type is OrderType.MARKET
        assert found.price is None
        assert "minimum distance" in found.reason

    def test_a_breakout_too_close_to_market_is_also_sent_at_market(self) -> None:
        found = shape_entry(
            side=Side.LONG,
            entry_price=Decimal("100.02"),
            mark_price=Decimal("100.00"),
            min_stop_distance=Decimal("0.05"),
        )
        assert found.order_type is OrderType.MARKET
        assert found.trigger_price is None

    def test_a_limit_at_the_minimum_distance_stays_a_limit(self) -> None:
        found = shape_entry(
            side=Side.LONG,
            entry_price=Decimal("100.00"),
            mark_price=Decimal("100.05"),
            min_stop_distance=Decimal("0.05"),
        )
        assert found.order_type is OrderType.LIMIT


class TestRefusals:
    @pytest.mark.parametrize(("entry", "mark"), [("0", "100"), ("-1", "100"), ("100", "0")])
    def test_a_non_positive_price_is_refused(self, entry: str, mark: str) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            shape_entry(side=Side.LONG, entry_price=Decimal(entry), mark_price=Decimal(mark))


class TestOrderSides:
    def test_opening_and_closing_are_opposites(self) -> None:
        """Position direction is not order direction: closing a long is a sell.

        Written the wrong way round this does not close a position, it doubles
        it, which is why it lives in one function rather than at each call site.
        """
        assert opening_order_side(Side.LONG) is OrderSide.BUY
        assert closing_order_side(Side.LONG) is OrderSide.SELL
        assert opening_order_side(Side.SHORT) is OrderSide.SELL
        assert closing_order_side(Side.SHORT) is OrderSide.BUY

    @pytest.mark.parametrize("side", list(Side))
    def test_every_side_has_both(self, side: Side) -> None:
        assert opening_order_side(side) is not closing_order_side(side)


class TestReason:
    def test_the_shape_says_why(self) -> None:
        """An order type alone does not tell an operator whether the bot thought
        it was buying a dip or a breakout."""
        assert "through the market" in shape(Side.LONG, "105").reason
        assert "rests against" in shape(Side.LONG, "95").reason
