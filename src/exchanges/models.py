"""Value objects the exchange layer exchanges with the rest of the system.

Everything here is a frozen dataclass over ``Decimal``. No ccxt types cross this
boundary, so the domain never learns that one venue calls a stop
``triggerStopPrice`` and another calls it ``stopPrice``.

:class:`SymbolSpec` is the important one. Every price and quantity the system
sends is rounded and validated through it, which is the structural answer to the
reference projects' single most expensive defect: they sent raw floats and let
the venue reject them, or worse, accept a size that was wrong by the contract
multiplier.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from src.domain.enums import (
    InstrumentKind,
    OrderSide,
    OrderStatus,
    OrderType,
    Side,
)
from src.domain.money import ZERO, Market, RoundDir, quantize_to_step
from src.exchanges.errors import MinNotionalError, SymbolNotSupportedError

# Re-exported: adapters and scripts import RoundDir from here because it is the
# vocabulary of this boundary, but it is defined in the domain -- rounding money
# is not something the exchange layer gets to have its own opinion about.
__all__ = [
    "Balance",
    "FillSnapshot",
    "HealthReport",
    "OrderSnapshot",
    "PositionSnapshot",
    "RoundDir",
    "SymbolSpec",
    "quantize_to_step",
]


@dataclass(frozen=True, slots=True)
class SymbolSpec:
    """A venue's trading rules for one market.

    Fetched from the venue, cached, and persisted so the pre-trade checks still
    work -- fail-closed, with a staleness flag -- when ``load_markets`` fails.
    The reference project fabricated these on failure, returning a tick size of
    0.0001 for every symbol including BTC, and every downstream number was then
    silently wrong.
    """

    symbol: str
    exchange_symbol: str
    base: str
    quote: str
    settle: str

    tick_size: Decimal
    step_size: Decimal
    #: Base-asset units per contract. Ignoring it sends a coin quantity where the
    #: venue expects contracts, which is wrong by exactly this factor.
    contract_size: Decimal = Decimal(1)
    #: What one tick of price movement is worth per unit, in the account
    #: currency. MT5 reports it; crypto venues do not and the risk engine uses
    #: the contract formula instead.
    tick_value: Decimal | None = None
    instrument_kind: InstrumentKind = InstrumentKind.CRYPTO_PERP
    #: MT5's own pip size, for display and for a broker's stop-level check.
    pip_size: Decimal | None = None
    #: Minimum distance from the market for a pending entry, in price units
    #: (broker stops_level * point). MT5 rejects a limit/stop closer with 10015
    #: Invalid price; the entry shaper uses this to send a near-market entry as
    #: a market order instead.
    min_stop_distance: Decimal = ZERO

    min_qty: Decimal | None = None
    max_qty: Decimal | None = None
    min_notional: Decimal | None = None
    max_notional: Decimal | None = None
    #: Often absent -- BingX reports None. The risk profile's own cap is what
    #: actually protects us; this is a courtesy check when the venue offers it.
    max_leverage: int | None = None
    is_active: bool = True
    fetched_at: datetime | None = None

    # -- rounding ----------------------------------------------------------

    def round_price(self, price: Decimal, direction: RoundDir = RoundDir.NEAREST) -> Decimal:
        return quantize_to_step(price, self.tick_size, direction)

    def round_amount(self, amount: Decimal, direction: RoundDir = RoundDir.DOWN) -> Decimal:
        """Quantities default to rounding DOWN.

        Rounding a quantity up would spend more than the risk budget allowed.
        Every other default in this file is neutral; this one is deliberately not.
        """
        return quantize_to_step(amount, self.step_size, direction)

    # -- sizing ------------------------------------------------------------

    def notional(self, price: Decimal, amount: Decimal) -> Decimal:
        """Position value in the account currency at ``price``.

        For a non-crypto symbol with a broker tick value, converting through
        ``tick_value / tick_size`` turns a quote-currency price (JPY, NZD, CAD)
        into the account currency. Without the conversion a GBPJPY position was
        valued in yen as if it were USD.
        """
        if (
            self.instrument_kind is not InstrumentKind.CRYPTO_PERP
            and self.tick_value is not None
            and self.tick_value > ZERO
            and self.tick_size > ZERO
        ):
            return price * amount * self.tick_value / self.tick_size
        return price * amount * self.contract_size

    def min_tradable_amount(self, price: Decimal) -> Decimal:
        """The smallest amount this venue will actually accept, at this price.

        Two independent floors apply and the binding one is whichever is larger.
        On BingX BTC that is not obvious: ``min_notional`` is 2 USDT, but
        ``min_qty`` of 0.0001 BTC is worth roughly 7 USDT, so the quantity floor
        binds and an order sized for 2 USDT is rejected. Checking only the
        notional -- as the reference did -- gets this wrong on most symbols.
        """
        floors = [self.min_qty or ZERO]
        if self.min_notional and price > ZERO:
            floors.append(self.min_notional / (price * self.contract_size))
        return self.round_amount(max(floors), RoundDir.UP)

    def validate(self, price: Decimal, amount: Decimal) -> None:
        """Raise if the venue would reject this order.

        Called before every submission. Cheaper than a round trip, and the error
        names the actual constraint rather than a venue error code.
        """
        if not self.is_active:
            raise SymbolNotSupportedError(f"{self.symbol} is not currently tradable")
        if amount <= ZERO:
            raise MinNotionalError(f"{self.symbol}: amount must be positive, got {amount}")

        if self.min_qty is not None and amount < self.min_qty:
            raise MinNotionalError(
                f"{self.symbol}: amount {amount} is below the minimum {self.min_qty}",
                symbol=self.symbol,
                minimum=str(self.min_qty),
            )
        if self.max_qty is not None and amount > self.max_qty:
            raise MinNotionalError(
                f"{self.symbol}: amount {amount} exceeds the maximum {self.max_qty}"
            )

        value = self.notional(price, amount)
        if self.min_notional is not None and value < self.min_notional:
            raise MinNotionalError(
                f"{self.symbol}: notional {value} is below the minimum {self.min_notional}",
                symbol=self.symbol,
                minimum=str(self.min_notional),
            )
        if self.max_notional is not None and value > self.max_notional:
            raise MinNotionalError(
                f"{self.symbol}: notional {value} exceeds the maximum {self.max_notional}"
            )


@dataclass(frozen=True, slots=True)
class Balance:
    """Account balance in the venue's settle asset.

    ``settle_asset`` is carried explicitly rather than assumed to be USDT.
    BingX's demo environment settles in **VST**, so code that reads
    ``balance["USDT"]`` gets nothing, sizes every position at zero, and places no
    orders at all -- without raising anything. Naming the asset makes that
    impossible to get wrong quietly.
    """

    settle_asset: str
    free: Decimal
    used: Decimal
    total: Decimal
    #: Total plus unrealised P&L. The number position sizing must use, since
    #: an open loser reduces what is actually risk-able.
    equity: Decimal | None = None
    raw: dict[str, Decimal] = field(default_factory=dict)

    @property
    def sizing_base(self) -> Decimal:
        """What percent-of-balance risk is computed against."""
        return self.equity if self.equity is not None else self.total


@dataclass(frozen=True, slots=True)
class PositionSnapshot:
    symbol: str
    side: Side
    contracts: Decimal
    entry_price: Decimal | None = None
    #: The venue's own position/order id, when it has one. MT5 uses the position
    #: ticket; a reconciler that only knows `(symbol, side)` cannot tell two
    #: parallel positions apart.
    ticket: str | None = None
    #: The venue-held protective levels, when the position carries them. An
    #: adopted position must not lose the stop the broker is already holding.
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    #: Last traded price, when the adapter could ask for it separately.  Keep
    #: it distinct from the mark: charts show trades while liquidation and the
    #: venue's unrealized P&L are normally mark-based.
    last_price: Decimal | None = None
    mark_price: Decimal | None = None
    liquidation_price: Decimal | None = None
    unrealized_pnl: Decimal | None = None
    leverage: int | None = None
    notional: Decimal | None = None

    @property
    def is_open(self) -> bool:
        return self.contracts > ZERO


@dataclass(frozen=True, slots=True)
class OrderSnapshot:
    """One order as the venue currently sees it."""

    client_order_id: str | None
    exchange_order_id: str | None
    symbol: str
    status: OrderStatus
    side: OrderSide
    order_type: OrderType
    amount: Decimal
    filled: Decimal = ZERO
    price: Decimal | None = None
    trigger_price: Decimal | None = None
    average: Decimal | None = None
    reduce_only: bool = False
    fee: Decimal | None = None
    fee_currency: str | None = None
    timestamp: datetime | None = None
    raw: dict[str, object] = field(default_factory=dict)

    @property
    def remaining(self) -> Decimal:
        return self.amount - self.filled


@dataclass(frozen=True, slots=True)
class FillSnapshot:
    """One execution. ``exchange_trade_id`` is the deduplication key.

    Fills arrive over the WebSocket and again over REST reconciliation; the
    database's unique constraint on this id makes the duplicate a no-op.
    """

    exchange_trade_id: str
    exchange_order_id: str | None
    client_order_id: str | None
    symbol: str
    side: OrderSide
    price: Decimal
    amount: Decimal
    fee: Decimal | None = None
    fee_currency: str | None = None
    is_maker: bool | None = None
    realized_pnl: Decimal | None = None
    timestamp: datetime | None = None
    #: Which hedge-mode position the execution belongs to, when the venue says.
    #: A sell is a long closing *or* a short opening, and only this tells them
    #: apart.
    position_side: Side | None = None
    #: The venue's own position ticket, when it reports one (MT5 does). It binds
    #: an execution to exactly the trade that opened it; symbol and side cannot,
    #: because the same symbol can be traded twice in a day.
    position_id: str | None = None
    #: The venue's word for the order that executed (BingX: ``STOP``,
    #: ``TAKE_PROFIT``, ``MARKET``...). Only a hint, for naming a close this
    #: system did not place.
    venue_order_type: str | None = None


@dataclass(frozen=True, slots=True)
class HealthReport:
    ok: bool
    detail: str
    clock_skew_ms: float | None = None
    settle_asset: str | None = None


if TYPE_CHECKING:
    # Never executed. It makes mypy prove that SymbolSpec really does satisfy the
    # domain's Market protocol, so the risk engine can size against a spec
    # without importing anything from the exchange layer. A field renamed on
    # either side becomes a build failure instead of a runtime AttributeError
    # somewhere inside position sizing.
    def _spec_is_a_market(spec: SymbolSpec) -> Market:
        return spec
