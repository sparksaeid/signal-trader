"""What kind of order an entry price actually is, given where the market is.

One rule, and it is the single most valuable thing in the reference projects'
Binance adapter: **an entry order must not fill at a price the signal did not
describe.**

A channel that says "long at 45000" while the market is at 44000 is describing a
breakout. Sent as a limit buy at 45000 that order fills instantly at 44000 --
nominally a better price, and a different trade. The position opens now instead
of on the break, and the stop that was 1000 away from the intended entry is
suddenly 100 away from the real one, which is inside the noise. The size was
computed for the first geometry and the position is living in the second.

So the price the signal names is compared with the market, and the order type
follows:

============ ==================== ==========================================
side         entry vs mark        order
============ ==================== ==========================================
long         at or below          **limit** -- rest, and wait for the dip
long         above                **stop-market** -- trigger on the break up
short        at or above          **limit** -- rest, and wait for the bounce
short        below                **stop-market** -- trigger on the break down
============ ==================== ==========================================

Equality resolves to a limit on purpose. A limit at the touch either fills at
the price asked for or rests as a maker, and neither outcome is a surprise; a
trigger sitting exactly on the mark is a round trip that buys nothing.

Pure, and tested from both sides of every branch. Nothing here reads a clock, a
database or an exchange -- the mark price is passed in, because the caller is
the one that has to decide how stale a price it is willing to act on.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from src.domain.enums import EntryOrderType, OrderSide, OrderType, Side
from src.domain.money import ZERO


@dataclass(frozen=True, slots=True)
class EntryShape:
    """How one entry leg should be sent.

    ``price`` and ``trigger_price`` are exactly the fields
    :class:`~src.exchanges.port.EntryRequest` validates, so a shape maps onto a
    request without a second decision being taken anywhere.
    """

    order_type: OrderType
    price: Decimal | None = None
    trigger_price: Decimal | None = None
    #: Why this shape, in words, for the log line and the trade's notes. An
    #: order type on its own does not tell an operator whether the bot thought
    #: it was buying a dip or a breakout.
    reason: str = ""
    #: The profile asked for a limit that becomes a market order if it has not
    #: filled by the time the signal expires. Carried here rather than re-read
    #: from the profile later, so the expiry sweeper does not have to resolve
    #: the whole settings chain again to find out what to do.
    market_on_expiry: bool = False

    @property
    def is_immediate(self) -> bool:
        """Will this order be filled by the venue at once, rather than resting?"""
        return self.order_type is OrderType.MARKET


def shape_entry(
    *,
    side: Side,
    entry_price: Decimal,
    mark_price: Decimal,
    preference: EntryOrderType = EntryOrderType.LIMIT,
    min_stop_distance: Decimal = ZERO,
) -> EntryShape:
    """Decide the order type for one entry leg.

    ``preference`` is the risk profile's ``order_type``. ``MARKET`` overrides
    everything -- an owner who asked to be filled now has asked to be filled
    now, and the price comparison is not a veto over that.

    ``min_stop_distance`` is the venue's minimum distance from market for a
    pending order. A broker rejects a limit/stop closer than that with 10015
    Invalid price (EURUSD/GBPUSD live entries were 2 points out against 5/10).
    A near-market entry is therefore sent at market instead: the signal asked
    for a price essentially at the current market, and a pending order cannot
    represent it.
    """
    if entry_price <= ZERO:
        raise ValueError(f"entry price must be positive, got {entry_price}")
    if mark_price <= ZERO:
        raise ValueError(f"mark price must be positive, got {mark_price}")

    if preference is EntryOrderType.MARKET:
        return EntryShape(order_type=OrderType.MARKET, reason="profile asks for market entries")

    market_on_expiry = preference is EntryOrderType.LIMIT_THEN_MARKET
    if min_stop_distance > ZERO and abs(entry_price - mark_price) < min_stop_distance:
        return EntryShape(
            order_type=OrderType.MARKET,
            reason=(
                f"entry {entry_price} is within the venue's {min_stop_distance} minimum "
                f"distance from market {mark_price}; sent at market instead of a pending order"
            ),
            market_on_expiry=market_on_expiry,
        )
    breakout = entry_price > mark_price if side is Side.LONG else entry_price < mark_price

    if breakout:
        return EntryShape(
            order_type=OrderType.STOP_MARKET,
            trigger_price=entry_price,
            reason=(
                f"entry {entry_price} is through the market at {mark_price}; "
                "a limit would fill immediately at a price the signal did not name"
            ),
            market_on_expiry=market_on_expiry,
        )

    return EntryShape(
        order_type=OrderType.LIMIT,
        price=entry_price,
        reason=f"entry {entry_price} rests against the market at {mark_price}",
        market_on_expiry=market_on_expiry,
    )


def opening_order_side(side: Side) -> OrderSide:
    """The order direction that opens or adds to a position of this side."""
    return OrderSide.BUY if side is Side.LONG else OrderSide.SELL


def closing_order_side(side: Side) -> OrderSide:
    """The order direction that reduces a position of this side.

    Trivial, and in one place on purpose. Position direction is not order
    direction -- closing a long is a *sell* -- and every take-profit, every
    stop and every close order in this system is built from this function. An
    inline ``BUY if ... else SELL`` written the wrong way round does not close a
    position, it doubles it.
    """
    return OrderSide.SELL if side is Side.LONG else OrderSide.BUY


__all__ = ["EntryShape", "closing_order_side", "opening_order_side", "shape_entry"]
