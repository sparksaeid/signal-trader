"""Paper trading as a first-class adapter, not a special case.

``PaperExchangeAdapter`` implements the same port as BingX, is registered as an
``exchange_account`` like any other, and writes the same rows. That is the whole
design: the Mini App, every report, every notification and the entire execution
path work unchanged, so a week of paper trading exercises the code that will run
live rather than a parallel imitation of it.

It also uses **real market data** -- the venue's public specs and prices, through
the same conversion the live adapter uses. Paper and live therefore agree on tick
size, step size and minimum notional, which is where a hand-rolled simulator
usually diverges and makes a paper run prove nothing.

What is simulated, honestly
---------------------------

* market, limit and trigger orders, with the trigger direction fixed at
  placement the way a venue fixes it;
* reduce-only semantics, including a leg becoming a no-op once the position is
  flat;
* stops and take-profits attached to an entry, materialised when the entry fills;
* weighted-average entry price, realised P&L on every reduction, taker and maker
  fees, and a flat slippage on anything that fills at market;
* a margin check against free balance, so an oversized order is refused here as
  it would be there.

What is **not** simulated, equally honestly
-------------------------------------------

* partial fills -- every fill is complete;
* order-book depth, so slippage is a flat rate rather than a function of size;
* funding payments and liquidation (phase 5, once the fee model is settled);
* maintenance margin, so a position that would be liquidated live survives here;
* **intrabar range.** A tick is one mark price, not a candle. A real bar that
  wicked down through the stop and up through the target would hit one of them
  live; here only whichever side the next observed price is on can trigger. That
  flatters a volatile market, and the honest fix is to drive the simulation from
  OHLCV rather than a scalar -- phase 5, when the fill model is revisited.

Those absences flatter results, which is why they are listed rather than left to
be discovered. Within one tick, legs that *do* cross are resolved stops first:
the pessimistic reading, because a simulator that assumes the favourable
ordering is a simulator that lies.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum, auto
from typing import Any, Protocol

import ccxt
import ccxt.async_support as ccxt_async

from src.config.logging import get_logger
from src.domain.enums import (
    MarginMode,
    OrderPurpose,
    OrderSide,
    OrderStatus,
    OrderType,
    PositionMode,
    Side,
)
from src.exchanges.capabilities import PAPER, Capabilities
from src.exchanges.ccxt_base import swap_specs, to_decimal
from src.exchanges.errors import (
    InsufficientFundsError,
    InvalidOrderError,
    NotSupportedError,
    OrderNotFoundError,
    SymbolNotSupportedError,
    TransientExchangeError,
)
from src.exchanges.models import (
    Balance,
    FillSnapshot,
    HealthReport,
    OrderSnapshot,
    PositionSnapshot,
    RoundDir,
    SymbolSpec,
)
from src.exchanges.port import (
    AmendStopRequest,
    BracketAck,
    BracketRequest,
    EntryRequest,
    LegFailure,
    OrderAck,
    ProtectiveRequest,
    StopSpec,
)

log = get_logger(__name__)

ZERO = Decimal(0)
BPS = Decimal(10_000)


@dataclass(frozen=True, slots=True)
class Candle:
    """One bar, and the reason this simulator is not driven by a scalar.

    A single mark price cannot cross a stop below the market and a target above
    it in the same tick, so a simulator fed scalars silently never models the
    case that hurts most: a wick through both. The position looks like it took
    the target when it may well have been stopped first.

    What a bar can say is that both were *reached*. What no bar can say is in
    which order, because OHLC does not carry a path. So the resolution is fixed
    and pessimistic -- stops before targets -- for the same reason the rest of
    this file is: a simulator that assumes the favourable ordering is a
    simulator that lies, and the only thing worse than no evidence is evidence
    that flatters.
    """

    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal

    def reached_above(self, price: Decimal) -> bool:
        return self.high >= price

    def reached_below(self, price: Decimal) -> bool:
        return self.low <= price

    @property
    def spans_both(self) -> bool:
        """Did this bar have a range at all? A flat bar is a scalar in disguise."""
        return self.high > self.low


class MarketData(Protocol):
    """Where the simulator gets its specs and its prices.

    ``candle`` is what makes an intrabar wick visible. Returning ``None`` is a
    valid answer -- it means "scalar only", and the simulator falls back to the
    single-price behaviour rather than pretending to a resolution it does not
    have.
    """

    async def load(self) -> None: ...
    async def close(self) -> None: ...
    def spec(self, symbol: str) -> SymbolSpec: ...
    def symbols(self) -> Sequence[str]: ...
    async def price(self, symbol: str) -> Decimal: ...
    async def candle(self, symbol: str) -> Candle | None: ...


class CcxtPublicMarketData:
    """Real specs and real prices, from public endpoints and no credentials.

    Public market data needs no API key, so paper trading works before an account
    exists -- and it goes through the same proxy as everything else, because the
    client is built with the same kwargs.
    """

    def __init__(
        self,
        exchange_id: str,
        *,
        proxy_kwargs: Mapping[str, str] | None = None,
        timeout_ms: int = 20_000,
        use_candles: bool = False,
        timeframe: str = "1m",
    ) -> None:
        self._use_candles = use_candles
        self._timeframe = timeframe
        exchange_class = getattr(ccxt_async, exchange_id)
        self._client: Any = exchange_class(
            {
                "enableRateLimit": True,
                "timeout": timeout_ms,
                "options": {"defaultType": "swap"},
                **dict(proxy_kwargs or {}),
            }
        )
        self._specs: dict[str, SymbolSpec] = {}

    async def load(self) -> None:
        markets = await self._client.load_markets()
        self._specs = swap_specs(
            markets,
            tick_size_mode=self._client.precisionMode == ccxt.TICK_SIZE,
            at=datetime.now(tz=UTC),
        )

    async def close(self) -> None:
        await self._client.close()

    def spec(self, symbol: str) -> SymbolSpec:
        spec = self._specs.get(symbol)
        if spec is None:
            raise SymbolNotSupportedError(f"{symbol} is not a swap market", symbol=symbol)
        return spec

    def symbols(self) -> Sequence[str]:
        return tuple(self._specs)

    async def price(self, symbol: str) -> Decimal:
        ticker = await self._client.fetch_ticker(symbol)
        for key in ("mark", "markPrice", "last", "close"):
            price = to_decimal((ticker.get("info") or {}).get(key) or ticker.get(key))
            if price and price > ZERO:
                return price
        raise TransientExchangeError(f"no usable price for {symbol}", symbol=symbol)

    async def candle(self, symbol: str) -> Candle | None:
        """The current bar, when the caller asked for candles.

        Off by default because it is a second network call per poll and most
        callers do not need it. Turned on, it is what lets a paper run model a
        wick through both the stop and the target -- and a run that cannot model
        that is a run whose losing days are missing.
        """
        if not self._use_candles:
            return None
        try:
            bars = await self._client.fetch_ohlcv(symbol, self._timeframe, limit=1)
        except Exception as exc:
            log.debug("paper.candle_unavailable", symbol=symbol, error=str(exc))
            return None
        if not bars:
            return None
        _at, open_, high, low, close = bars[-1][:5]
        values = [to_decimal(value) for value in (open_, high, low, close)]
        if any(value is None or value <= ZERO for value in values):
            return None
        return Candle(
            open=values[0],  # type: ignore[arg-type]
            high=values[1],  # type: ignore[arg-type]
            low=values[2],  # type: ignore[arg-type]
            close=values[3],  # type: ignore[arg-type]
        )


class StaticMarketData:
    """Fixed specs, and a price -- or a whole bar -- the caller moves.

    ``candles`` is empty by default, so a test that only sets ``prices`` gets
    exactly the old scalar behaviour. Setting one is how a test asks "what
    happens when the bar reaches both the stop and the target", which is the
    question a scalar cannot pose.
    """

    def __init__(
        self,
        specs: Mapping[str, SymbolSpec],
        prices: Mapping[str, Decimal],
        candles: Mapping[str, Candle] | None = None,
    ) -> None:
        self._specs = dict(specs)
        self.prices = dict(prices)
        self.candles: dict[str, Candle] = dict(candles or {})

    async def load(self) -> None:
        return None

    async def close(self) -> None:
        return None

    def spec(self, symbol: str) -> SymbolSpec:
        spec = self._specs.get(symbol)
        if spec is None:
            raise SymbolNotSupportedError(f"{symbol} is not a swap market", symbol=symbol)
        return spec

    def symbols(self) -> Sequence[str]:
        return tuple(self._specs)

    async def price(self, symbol: str) -> Decimal:
        price = self.prices.get(symbol)
        if price is None:
            raise TransientExchangeError(f"no price for {symbol}", symbol=symbol)
        return price

    async def candle(self, symbol: str) -> Candle | None:
        return self.candles.get(symbol)

    def bar(self, symbol: str, *, high: Decimal, low: Decimal, close: Decimal) -> None:
        """Set a bar and move the scalar price to its close, in one call.

        The two must agree: leaving ``prices`` behind would mean the fallback
        path and the candle path disagreed about where the market is, and a test
        could pass for the wrong reason.
        """
        self.candles[symbol] = Candle(
            open=self.prices.get(symbol, close), high=high, low=low, close=close
        )
        self.prices[symbol] = close


def _reached(price: Decimal, candle: Candle | None, level: Decimal, *, above: bool) -> bool:
    """Did the market get to ``level`` this tick?

    With a bar, the question is whether the *range* reached it, which is what
    makes an intrabar wick visible at all. Without one it falls back to the
    scalar comparison -- the same answer a single mark price has always given,
    and honest about being a lower bound rather than pretending otherwise.
    """
    if candle is not None:
        return candle.reached_above(level) if above else candle.reached_below(level)
    return price >= level if above else price <= level


class _Cross(StrEnum):
    """Which way a trigger has to be crossed to fire.

    Decided when the order is placed, from the price at that moment, exactly as a
    venue decides it. Re-deriving it later from the current price would let an
    order fire the instant it is placed.
    """

    ABOVE = auto()
    BELOW = auto()


@dataclass
class _PaperOrder:
    client_order_id: str
    exchange_order_id: str
    symbol: str
    side: OrderSide
    purpose: OrderPurpose
    order_type: OrderType
    amount: Decimal
    price: Decimal | None = None
    trigger_price: Decimal | None = None
    cross: _Cross | None = None
    reduce_only: bool = False
    status: OrderStatus = OrderStatus.OPEN
    filled: Decimal = ZERO
    average: Decimal | None = None
    attached_stop: StopSpec | None = None
    attached_take_profit: StopSpec | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))

    @property
    def is_live(self) -> bool:
        return self.status in (OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED)


@dataclass
class _PaperPosition:
    symbol: str
    side: Side
    contracts: Decimal
    entry_price: Decimal
    leverage: int


@dataclass(frozen=True, slots=True)
class PaperConfig:
    account_id: int
    #: The venue whose market data drives the simulation. Paper on BingX data is
    #: paper on BingX; the specs and prices are that venue's.
    venue: str = "bingx"
    settle_asset: str = "USDT"
    starting_balance: Decimal = Decimal(10_000)
    taker_fee_bps: Decimal = Decimal(5)
    maker_fee_bps: Decimal = Decimal(2)
    #: Applied to anything that fills at market, in the direction that hurts.
    slippage_bps: Decimal = Decimal(2)
    default_leverage: int = 5
    #: One-way nets an opposing order against the open position; hedge keeps a
    #: long and a short side by side. Simulated rather than assumed, because the
    #: two produce different P&L from the same sequence of orders.
    position_mode: PositionMode = PositionMode.ONEWAY


class PaperExchangeAdapter:
    """A venue that keeps its promises and costs nothing to be wrong on."""

    def __init__(
        self,
        config: PaperConfig,
        market_data: MarketData,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.config = config
        self.code = "paper"
        self.account_id = config.account_id
        self.capabilities: Capabilities = PAPER
        self._data = market_data
        self._clock = clock or (lambda: datetime.now(tz=UTC))

        self._orders: dict[str, _PaperOrder] = {}
        self._by_exchange_id: dict[str, _PaperOrder] = {}
        self._positions: dict[tuple[str, Side], _PaperPosition] = {}
        self._fills: list[FillSnapshot] = []
        self._leverage: dict[str, int] = {}
        self._balance = config.starting_balance
        self._position_mode = config.position_mode
        self._ids = itertools.count(1)

        self._order_events: asyncio.Queue[OrderSnapshot] = asyncio.Queue()
        self._fill_events: asyncio.Queue[FillSnapshot] = asyncio.Queue()
        self._position_events: asyncio.Queue[PositionSnapshot] = asyncio.Queue()
        self._balance_events: asyncio.Queue[Balance] = asyncio.Queue()

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        await self.load_markets()

    async def close(self) -> None:
        await self._data.close()

    async def health_check(self) -> HealthReport:
        return HealthReport(
            ok=True,
            detail=f"paper account; {self._balance} {self.config.settle_asset}",
            clock_skew_ms=0.0,
            settle_asset=self.config.settle_asset,
        )

    async def load_markets(self, *, reload: bool = False) -> None:
        await self._data.load()

    def spec(self, symbol: str) -> SymbolSpec:
        return self._data.spec(symbol)

    def round_price(self, symbol: str, price: Decimal, *, direction: RoundDir) -> Decimal:
        return self.spec(symbol).round_price(price, direction)

    def round_amount(self, symbol: str, amount: Decimal, *, direction: RoundDir) -> Decimal:
        return self.spec(symbol).round_amount(amount, direction)

    def validate_order(self, symbol: str, price: Decimal, amount: Decimal) -> None:
        self.spec(symbol).validate(price, amount)

    async def mark_price(self, symbol: str) -> Decimal:
        return await self._data.price(symbol)

    async def last_price(self, symbol: str) -> Decimal:
        return await self._data.price(symbol)

    # -- account -----------------------------------------------------------

    async def fetch_balance(self) -> Balance:
        used = self._margin_in_use()
        unrealized = await self._unrealized()
        return Balance(
            settle_asset=self.config.settle_asset,
            free=self._balance - used,
            used=used,
            total=self._balance,
            equity=self._balance + unrealized,
        )

    def _margin_in_use(self) -> Decimal:
        total = ZERO
        for position in self._positions.values():
            spec = self.spec(position.symbol)
            notional = spec.notional(position.entry_price, position.contracts)
            total += notional / Decimal(position.leverage)
        return total

    async def _unrealized(self) -> Decimal:
        total = ZERO
        for position in self._positions.values():
            price = await self._data.price(position.symbol)
            total += self._pnl(position, price, position.contracts)
        return total

    def _pnl(self, position: _PaperPosition, exit_price: Decimal, amount: Decimal) -> Decimal:
        spec = self.spec(position.symbol)
        direction = Decimal(position.side.sign)
        return (exit_price - position.entry_price) * amount * spec.contract_size * direction

    async def fetch_positions(
        self, symbols: Sequence[str] | None = None, *, fresh: bool = False
    ) -> Sequence[PositionSnapshot]:
        wanted = set(symbols) if symbols else None
        snapshots: list[PositionSnapshot] = []
        for position in self._positions.values():
            if wanted is not None and position.symbol not in wanted:
                continue
            price = await self._data.price(position.symbol)
            spec = self.spec(position.symbol)
            snapshots.append(
                PositionSnapshot(
                    symbol=position.symbol,
                    side=position.side,
                    contracts=position.contracts,
                    entry_price=position.entry_price,
                    mark_price=price,
                    unrealized_pnl=self._pnl(position, price, position.contracts),
                    leverage=position.leverage,
                    notional=spec.notional(price, position.contracts),
                )
            )
        return tuple(snapshots)

    async def set_leverage(self, symbol: str, leverage: int) -> None:
        self._leverage[symbol] = leverage

    async def set_margin_mode(self, symbol: str, mode: MarginMode) -> None:
        return None

    async def set_position_mode(self, *, hedge: bool) -> None:
        if self._positions:
            # Venues refuse this too: the mode decides what an open position
            # even means, so switching underneath one is not a coherent request.
            raise InvalidOrderError(
                "cannot change position mode while a position is open", venue=self.code
            )
        self._position_mode = PositionMode.HEDGE if hedge else PositionMode.ONEWAY

    async def fetch_position_mode(self) -> PositionMode:
        return self._position_mode

    # -- placing orders ----------------------------------------------------

    async def place_entry(self, request: EntryRequest) -> OrderAck:
        spec = self.spec(request.symbol)
        price = await self._data.price(request.symbol)
        reference = request.price or request.trigger_price or price
        spec.validate(reference, request.amount)

        # Leverage first: it is the denominator of the margin the next line
        # checks, so applying it afterwards would test the order against the
        # previous setting.
        if request.leverage:
            self._leverage[request.symbol] = request.leverage
        self._require_margin(request.symbol, reference, request.amount)

        order = self._record(
            client_order_id=request.client_order_id,
            symbol=request.symbol,
            side=request.side,
            purpose=OrderPurpose.ENTRY,
            order_type=request.order_type,
            amount=request.amount,
            price=request.price,
            trigger_price=request.trigger_price,
            current_price=price,
            attached_stop=request.stop_loss,
            attached_take_profit=request.take_profit,
        )

        if order.order_type is OrderType.MARKET:
            await self._fill(order, price, taker=True)

        return self._ack(order, stop_attached=request.stop_loss is not None)

    def _require_margin(self, symbol: str, price: Decimal, amount: Decimal) -> None:
        """Refuse an order the account could not actually afford.

        Simplified -- initial margin only, no maintenance requirement -- but it
        catches the class of mistake that matters here: a sizing bug that asks
        for a position several times the account.
        """
        spec = self.spec(symbol)
        leverage = Decimal(self._leverage.get(symbol, self.config.default_leverage))
        required = spec.notional(price, amount) / leverage
        free = self._balance - self._margin_in_use()
        if required > free:
            raise InsufficientFundsError(
                f"{symbol}: needs {required:.2f} margin, {free:.2f} free",
                venue=self.code,
                symbol=symbol,
            )

    async def place_bracket(self, request: BracketRequest) -> BracketAck:
        placed: list[OrderAck] = []
        failed: list[LegFailure] = []
        targets = tuple(leg for leg in request.legs if leg.purpose is not OrderPurpose.SL)

        for leg in (*request.stop_legs, *targets):
            try:
                placed.append(await self.place_protective(leg))
            except InvalidOrderError as exc:
                failed.append(
                    LegFailure(
                        client_order_id=leg.client_order_id, purpose=leg.purpose, reason=str(exc)
                    )
                )
        return BracketAck(placed=tuple(placed), failed=tuple(failed))

    async def place_protective(self, request: ProtectiveRequest) -> OrderAck:
        price = await self._data.price(request.symbol)
        order = self._record(
            client_order_id=request.client_order_id,
            symbol=request.symbol,
            side=request.side,
            purpose=request.purpose,
            order_type=OrderType.STOP_LIMIT
            if request.limit_price is not None
            else OrderType.STOP_MARKET,
            amount=request.amount,
            price=request.limit_price,
            trigger_price=request.trigger_price,
            current_price=price,
            reduce_only=True,
        )
        return self._ack(order)

    async def amend_stop(self, request: AmendStopRequest) -> OrderAck:
        ack = await self.place_protective(request.replacement)
        if request.previous_client_order_id:
            await self.cancel_order(
                request.replacement.symbol,
                client_order_id=request.previous_client_order_id,
                exchange_order_id=request.previous_exchange_order_id,
            )
        return ack

    async def amend_protection(
        self,
        symbol: str,
        side: Side,
        *,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> None:
        # The paper venue holds protection as orders, like a crypto exchange;
        # only a venue with one attached TP uses this path.
        raise NotSupportedError(
            "the paper venue holds its protection as separate orders", venue=self.code
        )

    async def close_position(
        self,
        symbol: str,
        side: Side,
        *,
        client_order_id: str,
        amount: Decimal | None = None,
    ) -> OrderAck:
        position = self._positions.get((symbol, side))
        if position is None:
            raise OrderNotFoundError(
                f"no open {side.value} position on {symbol}", venue=self.code, symbol=symbol
            )
        price = await self._data.price(symbol)
        order = self._record(
            client_order_id=client_order_id,
            symbol=symbol,
            side=OrderSide.SELL if side is Side.LONG else OrderSide.BUY,
            purpose=OrderPurpose.CLOSE,
            order_type=OrderType.MARKET,
            amount=amount or position.contracts,
            price=None,
            trigger_price=None,
            current_price=price,
            reduce_only=True,
        )
        await self._fill(order, price, taker=True)
        return self._ack(order)

    def _record(
        self,
        *,
        client_order_id: str,
        symbol: str,
        side: OrderSide,
        purpose: OrderPurpose,
        order_type: OrderType,
        amount: Decimal,
        price: Decimal | None,
        trigger_price: Decimal | None,
        current_price: Decimal,
        reduce_only: bool = False,
        attached_stop: StopSpec | None = None,
        attached_take_profit: StopSpec | None = None,
    ) -> _PaperOrder:
        if client_order_id in self._orders:
            # The same constraint the database enforces, enforced here too, so a
            # duplicate submission fails the same way on paper as it would live.
            raise InvalidOrderError(
                f"duplicate client order id {client_order_id!r}", venue=self.code
            )
        order = _PaperOrder(
            client_order_id=client_order_id,
            exchange_order_id=f"paper-{next(self._ids)}",
            symbol=symbol,
            side=side,
            purpose=purpose,
            order_type=order_type,
            amount=amount,
            price=price,
            trigger_price=trigger_price,
            cross=self._cross_for(trigger_price, current_price),
            reduce_only=reduce_only,
            attached_stop=attached_stop,
            attached_take_profit=attached_take_profit,
            created_at=self._clock(),
        )
        self._orders[order.client_order_id] = order
        self._by_exchange_id[order.exchange_order_id] = order
        return order

    @staticmethod
    def _cross_for(trigger_price: Decimal | None, current_price: Decimal) -> _Cross | None:
        if trigger_price is None:
            return None
        return _Cross.ABOVE if trigger_price > current_price else _Cross.BELOW

    # -- the simulation ----------------------------------------------------

    async def poll(self, symbol: str | None = None) -> None:
        """Advance the simulation to the current price.

        Called on a timer by the runtime, and directly by tests.

        Legs are resolved **stops first**, and with a candle that ordering is
        load-bearing rather than cosmetic. A bar whose low reaches the stop and
        whose high reaches the first target has genuinely touched both, and OHLC
        carries no path to say which came first -- so the pessimistic reading is
        the only honest one. Fed scalars instead, the two can never cross in one
        call and the ordering decides only between legs crossing the same way,
        such as two rungs of a ladder.
        """
        symbols = (
            [symbol] if symbol else sorted({o.symbol for o in self._orders.values() if o.is_live})
        )
        for market in symbols:
            live = [o for o in self._orders.values() if o.is_live and o.symbol == market]
            if not live:
                continue
            price = await self._data.price(market)
            candle = await self._data.candle(market)
            for order in sorted(live, key=lambda o: 0 if o.purpose is OrderPurpose.SL else 1):
                if not order.is_live:
                    continue
                await self._maybe_fill(order, price, candle)

    async def _maybe_fill(
        self, order: _PaperOrder, price: Decimal, candle: Candle | None = None
    ) -> None:
        if order.reduce_only and self._closes(order) not in self._positions:
            # Nothing left to reduce. The leg is spent, not pending -- leaving it
            # live would let it fire against a *later* position.
            order.status = OrderStatus.CANCELLED
            await self._emit_order(order)
            return

        if order.trigger_price is not None and order.cross is not None:
            crossed = _reached(
                price, candle, order.trigger_price, above=order.cross is _Cross.ABOVE
            )
            if crossed:
                # A market-on-trigger fills at the trigger, worsened by slippage.
                fill_price = order.price if order.price is not None else order.trigger_price
                await self._fill(order, fill_price, taker=True)
            return

        if order.price is not None:
            crossed = _reached(price, candle, order.price, above=order.side is not OrderSide.BUY)
            if crossed:
                # A resting limit order that fills is the maker.
                await self._fill(order, order.price, taker=False)

    async def _fill(self, order: _PaperOrder, price: Decimal, *, taker: bool) -> None:
        spec = self.spec(order.symbol)
        fill_price = self._with_slippage(price, order.side) if taker else price
        amount = order.amount

        if order.reduce_only:
            position = self._positions.get(self._closes(order))
            if position is None:
                order.status = OrderStatus.CANCELLED
                await self._emit_order(order)
                return
            # An oversized leg closes the position; it never flips it.
            amount = min(amount, position.contracts)

        fee_bps = self.config.taker_fee_bps if taker else self.config.maker_fee_bps
        fee = spec.notional(fill_price, amount) * fee_bps / BPS
        realized = self._apply_to_position(order, fill_price, amount)

        self._balance += realized - fee
        order.status = OrderStatus.FILLED
        order.filled = amount
        order.average = fill_price

        fill = FillSnapshot(
            exchange_trade_id=f"paper-fill-{next(self._ids)}",
            exchange_order_id=order.exchange_order_id,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            price=fill_price,
            amount=amount,
            fee=fee,
            fee_currency=self.config.settle_asset,
            is_maker=not taker,
            realized_pnl=realized,
            timestamp=self._clock(),
        )
        self._fills.append(fill)
        await self._fill_events.put(fill)
        await self._emit_order(order)

        touched = self._closes(order) if order.reduce_only else self._opens(order)
        if touched not in self._positions:
            await self._retire_protective(touched, except_for=order.client_order_id)

        await self._emit_position(*touched)
        await self._balance_events.put(await self.fetch_balance())

        if order.purpose is OrderPurpose.ENTRY:
            await self._materialise_attached(order, amount)

    async def _retire_protective(self, slot: tuple[str, Side], *, except_for: str) -> None:
        """That side is flat, so its remaining legs are spent.

        Retired immediately rather than on the next tick. A take-profit left
        resting after the stop closed the position would fire against whatever
        position exists *next* -- which is a different trade, possibly in the
        other direction.

        Scoped to the side that closed: in hedge mode the short's stop is none
        of the long's business, and retiring it would leave a live position
        unprotected.
        """
        for other in self._orders.values():
            if (
                other.reduce_only
                and other.is_live
                and self._closes(other) == slot
                and other.client_order_id != except_for
            ):
                other.status = OrderStatus.CANCELLED
                await self._emit_order(other)

    @staticmethod
    def _opens(order: _PaperOrder) -> tuple[str, Side]:
        """The position slot a plain order adds to."""
        return (order.symbol, Side.LONG if order.side is OrderSide.BUY else Side.SHORT)

    @staticmethod
    def _closes(order: _PaperOrder) -> tuple[str, Side]:
        """The position slot a reduce-only order closes: the opposite one."""
        return (order.symbol, Side.SHORT if order.side is OrderSide.BUY else Side.LONG)

    def _with_slippage(self, price: Decimal, side: OrderSide) -> Decimal:
        """Always in the direction that costs money."""
        drift = price * self.config.slippage_bps / BPS
        return price + drift if side is OrderSide.BUY else price - drift

    def _apply_to_position(self, order: _PaperOrder, price: Decimal, amount: Decimal) -> Decimal:
        """Update the position(s) and return the realised P&L of this fill.

        The one place the two position modes actually differ. A reduce-only
        order always closes the side it faces, in either mode. A plain order
        opens on its own side in hedge mode, but in one-way mode it first nets
        off whatever is open against it -- which is what "one-way" means, and
        why the same sequence of orders produces different P&L in each.
        """
        incoming = Side.LONG if order.side is OrderSide.BUY else Side.SHORT

        if order.reduce_only:
            # A sell reduce-only closes a long; a buy reduce-only closes a short.
            return self._reduce(order.symbol, incoming.opposite, price, amount)

        if self._position_mode is PositionMode.ONEWAY:
            opposing = self._positions.get((order.symbol, incoming.opposite))
            if opposing is not None:
                netted = min(amount, opposing.contracts)
                realized = self._reduce(order.symbol, incoming.opposite, price, netted)
                remainder = amount - netted
                if remainder > ZERO:
                    # It closed the old position and opened the other way.
                    self._increase(order.symbol, incoming, price, remainder)
                return realized

        self._increase(order.symbol, incoming, price, amount)
        return ZERO

    def _increase(self, symbol: str, side: Side, price: Decimal, amount: Decimal) -> None:
        position = self._positions.get((symbol, side))
        if position is None:
            self._positions[(symbol, side)] = _PaperPosition(
                symbol=symbol,
                side=side,
                contracts=amount,
                entry_price=price,
                leverage=self._leverage.get(symbol, self.config.default_leverage),
            )
            return
        total = position.contracts + amount
        position.entry_price = (position.entry_price * position.contracts + price * amount) / total
        position.contracts = total

    def _reduce(self, symbol: str, side: Side, price: Decimal, amount: Decimal) -> Decimal:
        position = self._positions.get((symbol, side))
        if position is None:
            return ZERO
        closing = min(amount, position.contracts)
        realized = self._pnl(position, price, closing)
        position.contracts -= closing
        if position.contracts <= ZERO:
            del self._positions[(symbol, side)]
        return realized

    async def _materialise_attached(self, entry: _PaperOrder, amount: Decimal) -> None:
        """Turn an entry's attached stop and target into real resting orders.

        This is what a venue does when it accepts a bracket: the protection does
        not exist as an order until there is a position for it to protect.
        """
        closing = OrderSide.SELL if entry.side is OrderSide.BUY else OrderSide.BUY
        price = await self._data.price(entry.symbol)
        for suffix, purpose, attached in (
            ("sl", OrderPurpose.SL, entry.attached_stop),
            ("tp", OrderPurpose.TP, entry.attached_take_profit),
        ):
            if attached is None:
                continue
            self._record(
                client_order_id=f"{entry.client_order_id}-{suffix}",
                symbol=entry.symbol,
                side=closing,
                purpose=purpose,
                order_type=OrderType.STOP_MARKET,
                amount=amount,
                price=attached.limit_price,
                trigger_price=attached.trigger_price,
                current_price=price,
                reduce_only=True,
            )

    # -- cancelling and reading -------------------------------------------

    async def cancel_order(
        self,
        symbol: str,
        *,
        client_order_id: str,
        exchange_order_id: str | None = None,
    ) -> None:
        order = self._orders.get(client_order_id) or (
            self._by_exchange_id.get(exchange_order_id) if exchange_order_id else None
        )
        if order is None or not order.is_live:
            # Already gone is success: the caller wanted it not to exist.
            return
        order.status = OrderStatus.CANCELLED
        await self._emit_order(order)

    async def cancel_all(self, symbol: str) -> None:
        for order in list(self._orders.values()):
            if order.symbol == symbol and order.is_live:
                order.status = OrderStatus.CANCELLED
                await self._emit_order(order)

    async def fetch_order(
        self,
        symbol: str,
        *,
        client_order_id: str,
        exchange_order_id: str | None = None,
    ) -> OrderSnapshot:
        order = self._orders.get(client_order_id) or (
            self._by_exchange_id.get(exchange_order_id) if exchange_order_id else None
        )
        if order is None:
            raise OrderNotFoundError(
                f"no order {client_order_id!r} on {symbol}", venue=self.code, symbol=symbol
            )
        return self._snapshot(order)

    async def find_order_by_client_id(
        self, symbol: str, client_order_id: str
    ) -> OrderSnapshot | None:
        order = self._orders.get(client_order_id)
        return self._snapshot(order) if order else None

    async def fetch_open_orders(self, symbol: str | None = None) -> Sequence[OrderSnapshot]:
        return tuple(
            self._snapshot(order)
            for order in self._orders.values()
            if order.is_live and (symbol is None or order.symbol == symbol)
        )

    async def fetch_my_trades(
        self, symbol: str | None = None, since: datetime | None = None
    ) -> Sequence[FillSnapshot]:
        return tuple(
            fill
            for fill in self._fills
            if (symbol is None or fill.symbol == symbol)
            and (since is None or (fill.timestamp is not None and fill.timestamp >= since))
        )

    # -- projection --------------------------------------------------------

    def _ack(self, order: _PaperOrder, *, stop_attached: bool = False) -> OrderAck:
        return OrderAck(
            client_order_id=order.client_order_id,
            exchange_order_id=order.exchange_order_id,
            symbol=order.symbol,
            status=order.status,
            purpose=order.purpose,
            filled=order.filled,
            average=order.average,
            stop_attached=stop_attached,
            submitted_at=order.created_at,
        )

    def _snapshot(self, order: _PaperOrder) -> OrderSnapshot:
        return OrderSnapshot(
            client_order_id=order.client_order_id,
            exchange_order_id=order.exchange_order_id,
            symbol=order.symbol,
            status=order.status,
            side=order.side,
            order_type=order.order_type,
            amount=order.amount,
            filled=order.filled,
            price=order.price,
            trigger_price=order.trigger_price,
            average=order.average,
            reduce_only=order.reduce_only,
            timestamp=order.created_at,
        )

    async def _emit_order(self, order: _PaperOrder) -> None:
        await self._order_events.put(self._snapshot(order))

    async def _emit_position(self, symbol: str, side: Side) -> None:
        position = self._positions.get((symbol, side))
        if position is None:
            # A flat marker, carrying the side that closed so a hedge-mode
            # consumer knows which of the two it refers to.
            await self._position_events.put(
                PositionSnapshot(symbol=symbol, side=side, contracts=ZERO)
            )
            return
        price = await self._data.price(symbol)
        await self._position_events.put(
            PositionSnapshot(
                symbol=symbol,
                side=position.side,
                contracts=position.contracts,
                entry_price=position.entry_price,
                mark_price=price,
                unrealized_pnl=self._pnl(position, price, position.contracts),
                leverage=position.leverage,
            )
        )

    # -- streams -----------------------------------------------------------

    async def stream_orders(self) -> AsyncIterator[OrderSnapshot]:
        while True:
            yield await self._order_events.get()

    async def stream_fills(self) -> AsyncIterator[FillSnapshot]:
        while True:
            yield await self._fill_events.get()

    async def stream_positions(self) -> AsyncIterator[PositionSnapshot]:
        while True:
            yield await self._position_events.get()

    async def stream_balance(self) -> AsyncIterator[Balance]:
        while True:
            yield await self._balance_events.get()
