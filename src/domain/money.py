"""Decimal arithmetic, and the one table that decides which way a price rounds.

Everything money-shaped in this system is a ``Decimal``, and every price that
reaches a venue has been snapped onto that venue's grid. This module owns both
halves of that: the arithmetic helpers, and :func:`rounding_for`, which answers
"which direction is the safe one" for a given price on a given side.

That question has a wrong answer that looks right. For a long position:

* the **entry** rounds *down* -- buying cheaper is better;
* the **stop** rounds *up* -- toward the entry, which makes the loss smaller;
* the **take-profit** rounds *down* -- toward the entry, which makes it likelier
  to actually fill.

So within one long trade, three prices round in two different directions, and
none of them follows from "round conservatively". Getting it wrong on the stop is
the expensive one: it silently widens the risk on every trade, and the reference
project did exactly that by reaching for ``ROUND_DOWN``.

Which is the second trap. ``ROUND_UP`` and ``ROUND_DOWN`` are *magnitude*-based:
they mean away from and toward zero. For signed reasoning about prices that is
the wrong answer half the time. ``ROUND_CEILING`` and ``ROUND_FLOOR`` are
directional and are what this module uses.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from enum import StrEnum
from typing import Protocol

from src.domain.enums import InstrumentKind, Side

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)
BPS = Decimal(10_000)


class RoundDir(StrEnum):
    """Which way to move a value onto the venue's grid.

    Mechanical, not semantic: this says *up*, and :func:`rounding_for` is what
    knows that up is the safe direction for a long's stop. Keeping them apart is
    why "round the stop toward safety" can be stated once instead of re-derived
    at every call site.
    """

    UP = "up"
    DOWN = "down"
    NEAREST = "nearest"

    @property
    def inverse(self) -> RoundDir:
        if self is RoundDir.UP:
            return RoundDir.DOWN
        if self is RoundDir.DOWN:
            return RoundDir.UP
        return RoundDir.NEAREST


_ROUNDING = {
    RoundDir.UP: ROUND_CEILING,
    RoundDir.DOWN: ROUND_FLOOR,
    RoundDir.NEAREST: ROUND_HALF_EVEN,
}


class PriceKind(StrEnum):
    """What a price is *for*, which is what decides its safe direction."""

    ENTRY = "entry"
    STOP = "stop"
    TAKE_PROFIT = "take_profit"


#: The whole rule, written once. Read it as: for this kind of price, on this
#: side, this is the direction that cannot hurt us.
#:
#: A long's stop sits below its entry, so rounding UP moves the stop *closer* and
#: the loss smaller. A long's take-profit sits above, so rounding DOWN moves it
#: closer and makes the fill likelier. Both are "toward the entry", which is the
#: sentence worth remembering -- but it is not the same ``RoundDir``, which is
#: why this is a table and not a rule of thumb.
_SAFE_DIRECTION: dict[tuple[PriceKind, Side], RoundDir] = {
    (PriceKind.ENTRY, Side.LONG): RoundDir.DOWN,
    (PriceKind.ENTRY, Side.SHORT): RoundDir.UP,
    (PriceKind.STOP, Side.LONG): RoundDir.UP,
    (PriceKind.STOP, Side.SHORT): RoundDir.DOWN,
    (PriceKind.TAKE_PROFIT, Side.LONG): RoundDir.DOWN,
    (PriceKind.TAKE_PROFIT, Side.SHORT): RoundDir.UP,
}


def rounding_for(kind: PriceKind, side: Side) -> RoundDir:
    """The direction that rounds this price toward safety."""
    return _SAFE_DIRECTION[(kind, side)]


def strip_exponent(value: Decimal) -> Decimal:
    """Trailing zeros off, but never into scientific notation.

    ``Decimal.normalize`` does the first and causes the second: it turns
    ``70000.0`` into ``7E+4``. That is the same number and the wrong string, and
    the string is what reaches the API payload, the notification and the Mini
    App. A price the owner cannot read is a price they cannot check.
    """
    normalized = value.normalize()
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent > 0:
        return normalized.quantize(ONE)
    return normalized


def quantize_to_step(value: Decimal, step: Decimal, direction: RoundDir) -> Decimal:
    """Snap ``value`` onto a multiple of ``step``.

    A ``step`` of zero or less means the venue reported no grid, in which case
    the value passes through untouched -- the caller has already refused to trade
    such a market, and silently inventing a grid here is what made the reference
    project's numbers wrong.
    """
    if step <= ZERO:
        return value
    steps = (value / step).quantize(ONE, rounding=_ROUNDING[direction])
    return strip_exponent(steps * step)


def percent_of(value: Decimal, percent: Decimal) -> Decimal:
    """``percent`` is written as it is spoken: 2.5 means 2.5%."""
    return value * percent / HUNDRED


def bps_of(value: Decimal, basis_points: Decimal) -> Decimal:
    return value * basis_points / BPS


def ratio_to_pct(part: Decimal, whole: Decimal) -> Decimal:
    """``part`` as a percentage of ``whole``. Zero when ``whole`` is zero.

    Zero rather than an exception because every caller is a gate or a report, and
    a division by zero in a gate must deny rather than crash the worker.
    """
    if whole == ZERO:
        return ZERO
    return part / whole * HUNDRED


def clamp(value: Decimal, low: Decimal, high: Decimal) -> Decimal:
    return max(low, min(high, value))


class Market(Protocol):
    """The venue's rules for one market, as the risk engine needs them.

    A Protocol rather than an import so the pure domain code never depends on the
    exchange layer. :class:`~src.exchanges.models.SymbolSpec` satisfies it
    structurally, and so does anything a test cares to hand in.
    """

    @property
    def symbol(self) -> str: ...
    @property
    def tick_size(self) -> Decimal: ...
    @property
    def step_size(self) -> Decimal: ...
    @property
    def contract_size(self) -> Decimal: ...
    @property
    def min_qty(self) -> Decimal | None: ...
    @property
    def max_qty(self) -> Decimal | None: ...
    @property
    def min_notional(self) -> Decimal | None: ...
    @property
    def max_notional(self) -> Decimal | None: ...
    @property
    def instrument_kind(self) -> InstrumentKind: ...
    @property
    def tick_value(self) -> Decimal | None: ...


def round_price(market: Market, price: Decimal, kind: PriceKind, side: Side) -> Decimal:
    """Snap a price to the venue's tick, in the direction that is safe for it."""
    return quantize_to_step(price, market.tick_size, rounding_for(kind, side))


def round_amount(market: Market, amount: Decimal, direction: RoundDir = RoundDir.DOWN) -> Decimal:
    """Snap a quantity to the venue's step.

    Defaults to DOWN, and that default is the only one in this module that is not
    neutral: rounding a quantity up spends more than the risk budget allowed.
    """
    return quantize_to_step(amount, market.step_size, direction)


def notional(market: Market, price: Decimal, amount: Decimal) -> Decimal:
    """Position value in the account currency, for sizing and margin.

    Crypto perps multiply quantity by the contract size directly. An MT5 symbol
    quoted in another currency (GBPJPY, USDJPY, AUDNZD) is worth ``price`` in
    that quote currency, not USD; treating it as USD overstated a GBPJPY
    position by the USDJPY rate (0.01 lot required 2,068 USD of margin instead
    of about 12.8 at 1:100). The broker's ``trade_tick_value`` is already in the
    account currency, so ``tick_value / tick_size`` is the contract's USD value
    per price unit.
    """
    tick_value = market.tick_value
    if (
        market.instrument_kind is not InstrumentKind.CRYPTO_PERP
        and tick_value is not None
        and tick_value > ZERO
        and market.tick_size > ZERO
    ):
        return price * amount * tick_value / market.tick_size
    return price * amount * market.contract_size
