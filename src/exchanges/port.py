"""The contract between the trading engine and any venue.

Everything above this line -- the risk engine, the executor, the reconciler, the
Mini App -- is written against this Protocol and never against ccxt. That is what
lets the paper adapter be a genuine test of the live path rather than a separate
code path that merely resembles it.

Three shapes in this file are load-bearing, and each one closes a specific defect
found in the reference projects:

* **``client_order_id`` is an input, never an output.** The caller mints it and
  commits it to the database *before* the request is made, so an ambiguous
  timeout is a question we can still ask. The reference let the exchange assign
  the id, which meant a timeout left nothing to look the order up by.
* **``EntryRequest.stop_loss``.** The stop travels with the entry, so on a venue
  that supports it the position is never unprotected. The reference placed the
  stop after detecting the fill, which is a naked window of seconds to minutes.
* **A protective order is reduce-only, structurally.** It is a property on
  :class:`ProtectiveRequest`, not a field, so no call site can place a
  take-profit that flips the position instead of closing it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from src.domain.enums import (
    MarginMode,
    OrderPurpose,
    OrderSide,
    OrderStatus,
    OrderType,
    PositionMode,
    Side,
)
from src.exchanges.capabilities import Capabilities
from src.exchanges.errors import InvalidOrderError
from src.exchanges.models import (
    Balance,
    FillSnapshot,
    HealthReport,
    OrderSnapshot,
    PositionSnapshot,
    RoundDir,
    SymbolSpec,
)

ZERO = Decimal(0)

#: Every order this system places carries this prefix, so the reconciler can tell
#: our orphans from orders the owner placed by hand in the venue's own app -- and
#: cancel only the former.
CLIENT_ORDER_ID_PREFIX = "sst"


def make_client_order_id(*, trade_id: int, purpose: OrderPurpose, leg: int, nonce: str) -> str:
    """``sst-1234-tp-2-a1b2c3d4``.

    Kept short on purpose: venues cap this field (BingX at 40 characters), and a
    truncated id would be a *silently* unrecoverable order.
    """
    order_id = f"{CLIENT_ORDER_ID_PREFIX}-{trade_id}-{purpose.value}-{leg}-{nonce}"
    if len(order_id) > 40:
        raise ValueError(f"client order id is too long for the venue: {order_id!r}")
    return order_id


def is_ours(client_order_id: str | None) -> bool:
    """Did this system place the order? The reconciler cancels only its own."""
    if client_order_id is None:
        return False
    return client_order_id.startswith(f"{CLIENT_ORDER_ID_PREFIX}-")


def trade_id_of(client_order_id: str | None) -> int | None:
    """Which trade this order belongs to, read out of its own id.

    The id is the only handle that survives everything -- a restart, a lost
    response, a row that was never committed -- so it carries enough to say what
    the order was *for*. Two callers need that: the reconciler, deciding whether
    an order on the venue is an orphan of ours; and the bracket manager, taking
    protection off a position without touching the other side of a hedge on the
    same symbol.

    A venue may append its own suffix to a linked order -- an attached stop
    commonly comes back as ``<parent>-sl`` -- so only the prefix is parsed and
    the rest is ignored on purpose.
    """
    if not is_ours(client_order_id):
        return None
    parts = (client_order_id or "").split("-")
    if len(parts) < 2 or not parts[1].isdigit():
        return None
    return int(parts[1])


class TriggerBy(StrEnum):
    """Which price a stop or take-profit watches.

    ``MARK`` is the default everywhere in this system. The last-traded price on a
    perpetual can wick well past the mark during thin liquidity, and a stop
    watching it gets picked off at a price the market never really reached.
    """

    MARK = "mark"
    LAST = "last"
    INDEX = "index"


@dataclass(frozen=True, slots=True)
class StopSpec:
    """A protective trigger attached to another order.

    ``limit_price is None`` means market-on-trigger, which is the right default
    for a stop: a stop-limit that does not fill is not a stop.
    """

    trigger_price: Decimal
    limit_price: Decimal | None = None
    trigger_by: TriggerBy = TriggerBy.MARK

    def __post_init__(self) -> None:
        if self.trigger_price <= ZERO:
            raise InvalidOrderError(f"trigger price must be positive, got {self.trigger_price}")


@dataclass(frozen=True, slots=True)
class EntryRequest:
    """One order that opens or adds to a position.

    ``stop_loss`` is the whole point. Where :attr:`Capabilities.stop_on_entry` is
    true the adapter attaches it to this same request and the venue holds it from
    the instant the position exists.
    """

    symbol: str
    side: OrderSide
    amount: Decimal
    client_order_id: str
    order_type: OrderType = OrderType.MARKET
    #: Required for a limit order; the limit price.
    price: Decimal | None = None
    #: Required for a stop-entry; the price at which this order activates.
    trigger_price: Decimal | None = None
    stop_loss: StopSpec | None = None
    #: A single attached take-profit. The full ladder goes through
    #: :meth:`ExchangeAdapter.place_bracket`; this is for the one-target case.
    take_profit: StopSpec | None = None
    leverage: int | None = None
    margin_mode: MarginMode | None = None
    post_only: bool = False

    def __post_init__(self) -> None:
        if self.amount <= ZERO:
            raise InvalidOrderError(f"{self.symbol}: amount must be positive, got {self.amount}")
        if self.order_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and self.price is None:
            raise InvalidOrderError(f"{self.symbol}: a {self.order_type.value} order needs a price")
        if (
            self.order_type in (OrderType.STOP_MARKET, OrderType.STOP_LIMIT)
            and self.trigger_price is None
        ):
            raise InvalidOrderError(
                f"{self.symbol}: a {self.order_type.value} entry needs a trigger price"
            )

    @property
    def carries_protection(self) -> bool:
        return self.stop_loss is not None


@dataclass(frozen=True, slots=True)
class ProtectiveRequest:
    """One take-profit or stop-loss leg against an existing position.

    :attr:`reduce_only` is a property rather than a field, and that is deliberate.
    A protective order that is not reduce-only does not close a position, it
    doubles it -- and "remember to pass reduce_only" is exactly the kind of rule
    this project replaces with something unrepresentable.
    """

    symbol: str
    side: OrderSide
    amount: Decimal
    client_order_id: str
    purpose: OrderPurpose
    trigger_price: Decimal
    limit_price: Decimal | None = None
    trigger_by: TriggerBy = TriggerBy.MARK

    def __post_init__(self) -> None:
        if self.purpose not in (OrderPurpose.TP, OrderPurpose.SL):
            raise InvalidOrderError(f"a protective order is TP or SL, not {self.purpose.value}")
        if self.amount <= ZERO:
            raise InvalidOrderError(f"{self.symbol}: amount must be positive, got {self.amount}")
        if self.trigger_price <= ZERO:
            raise InvalidOrderError(f"{self.symbol}: trigger price must be positive")

    @property
    def reduce_only(self) -> bool:
        return True


@dataclass(frozen=True, slots=True)
class BracketRequest:
    """The protective orders for one position, placed together.

    Sent as one request where the venue supports batching, so the ladder is one
    round trip rather than N -- the reference placed them in a Python loop with a
    two-second sleep between each.
    """

    symbol: str
    legs: tuple[ProtectiveRequest, ...]

    def __post_init__(self) -> None:
        if not self.legs:
            raise InvalidOrderError(f"{self.symbol}: a bracket needs at least one leg")
        wrong = [leg.symbol for leg in self.legs if leg.symbol != self.symbol]
        if wrong:
            raise InvalidOrderError(
                f"{self.symbol}: every leg must be for the same symbol, got {sorted(set(wrong))}"
            )

    @property
    def stop_legs(self) -> tuple[ProtectiveRequest, ...]:
        return tuple(leg for leg in self.legs if leg.purpose is OrderPurpose.SL)


@dataclass(frozen=True, slots=True)
class AmendStopRequest:
    """Move a stop -- to break-even, or up a trailing ladder.

    The previous order's ids are carried so the adapter can retire it, but the
    order of operations is fixed and is the reason this is one request rather
    than a cancel followed by a place: **the replacement goes on first**. For the
    moment both are live the position is over-protected, which is harmless
    because both are reduce-only. Cancelling first would leave it unprotected,
    which is not.
    """

    replacement: ProtectiveRequest
    previous_client_order_id: str | None = None
    previous_exchange_order_id: str | None = None


@dataclass(frozen=True, slots=True)
class OrderAck:
    """What the venue said when an order was submitted.

    ``stop_attached`` is not cosmetic: the protection watchdog uses it to decide
    whether this position already has a stop the venue is holding, or whether one
    still has to be placed and the clock is running.
    """

    client_order_id: str
    exchange_order_id: str | None
    symbol: str
    status: OrderStatus
    purpose: OrderPurpose = OrderPurpose.ENTRY
    filled: Decimal = ZERO
    average: Decimal | None = None
    stop_attached: bool = False
    submitted_at: datetime | None = None
    raw: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class LegFailure:
    """One bracket leg the venue refused.

    Carried rather than raised, because a partly-placed bracket is a real state
    that has to be reported precisely: the caller decides between retrying the
    leg and closing the position, and it cannot decide without knowing which legs
    are live.
    """

    client_order_id: str
    purpose: OrderPurpose
    reason: str
    #: The venue refused because the position is no longer there. Not a
    #: protection failure: there is nothing left to protect.
    position_gone: bool = False


@dataclass(frozen=True, slots=True)
class BracketAck:
    placed: tuple[OrderAck, ...] = ()
    failed: tuple[LegFailure, ...] = ()
    #: Legs whose outcome the venue never confirmed either way.
    #:
    #: **A partly-placed bracket needs three answers, not two.** The legs go up
    #: one at a time and the stop goes first, so an ambiguous timeout on a
    #: take-profit used to be raised -- discarding `placed`, which already held
    #: the stop's confirmed acknowledgement. The caller then marked *every* leg
    #: UNKNOWN, so a stop the venue had definitely accepted was recorded as in
    #: doubt: the trade read as unprotected, and the next sync, finding no live
    #: stop of ours, would place a second one over it.
    #:
    #: Carried rather than raised, for the same reason `failed` is: which legs
    #: are live is exactly what the caller cannot decide without.
    unknown: tuple[LegFailure, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.failed and not self.unknown

    @property
    def stop_is_live(self) -> bool:
        """Did the stop leg make it? The only question the watchdog cares about.

        A bracket whose take-profit legs all failed is a disappointment; one
        whose stop failed is an emergency, and the two must not be reported by
        the same flag.
        """
        return any(ack.purpose is OrderPurpose.SL for ack in self.placed)


class ExchangeAdapter(Protocol):
    """Everything the trading engine may ask of a venue.

    Implementations: :class:`src.exchanges.bingx.BingXAdapter` and
    :class:`src.exchanges.paper.PaperExchangeAdapter`. The contract suite in
    ``tests/contract/`` runs against every one of them, so "it works on paper"
    means the same calls in the same order also work live.

    Every method raises only from :mod:`src.exchanges.errors`. A ccxt exception
    escaping this boundary is a bug in the adapter.
    """

    code: str
    account_id: int
    capabilities: Capabilities

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        """Open connections and load markets. Called once by the composition root."""
        ...

    async def close(self) -> None: ...

    async def health_check(self) -> HealthReport: ...

    # -- markets and precision --------------------------------------------

    async def load_markets(self, *, reload: bool = False) -> None: ...

    def spec(self, symbol: str) -> SymbolSpec:
        """Cached, synchronous. Raises ``SymbolNotSupportedError`` if unknown.

        Synchronous on purpose: the risk engine is pure and must not await, and a
        spec that could be fetched lazily would be a network call in the middle
        of position sizing.
        """
        ...

    def round_price(self, symbol: str, price: Decimal, *, direction: RoundDir) -> Decimal: ...

    def round_amount(self, symbol: str, amount: Decimal, *, direction: RoundDir) -> Decimal: ...

    def validate_order(self, symbol: str, price: Decimal, amount: Decimal) -> None:
        """Raise if the venue would reject this. Cheaper than finding out."""
        ...

    async def mark_price(self, symbol: str) -> Decimal: ...

    async def last_price(self, symbol: str) -> Decimal:
        """The last traded price: what a chart of this market shows."""
        ...

    # -- account -----------------------------------------------------------

    async def fetch_balance(self) -> Balance: ...

    async def fetch_positions(
        self, symbols: Sequence[str] | None = None, *, fresh: bool = False
    ) -> Sequence[PositionSnapshot]: ...

    async def set_leverage(self, symbol: str, leverage: int) -> None: ...

    async def set_margin_mode(self, symbol: str, mode: MarginMode) -> None: ...

    async def set_position_mode(self, *, hedge: bool) -> None: ...

    async def fetch_position_mode(self) -> PositionMode:
        """Which mode the venue believes this account is in.

        A read, not an assumption, because the mismatch is expensive and its
        symptom is misleading. Both modes are supported and the account row
        says which one this account uses -- but an order shaped for one mode
        is rejected by the other, and BingX reports that as a complaint about
        a ``PositionSide`` field no call site ever sets. Checking up front
        turns it into one clear sentence at startup.
        """
        ...

    # -- writes ------------------------------------------------------------

    async def place_entry(self, request: EntryRequest) -> OrderAck:
        """Open or add to a position, with the stop attached where supported.

        Raises ``AmbiguousResultError`` when the outcome is genuinely unknown.
        The caller must **not** retry: it marks the order ``UNKNOWN`` and
        reconciles by ``client_order_id``.
        """
        ...

    async def place_bracket(self, request: BracketRequest) -> BracketAck: ...

    async def amend_stop(self, request: AmendStopRequest) -> OrderAck: ...

    async def amend_protection(
        self,
        symbol: str,
        side: Side,
        *,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> None:
        """Move the stop and the one take-profit a position can hold.

        A venue with one attached TP (MT5) stores both as properties of the
        position, not as separate orders. Moving the stop through
        ``amend_stop`` alone would clear the TP, so the two travel together.
        ``None`` clears that side.
        """
        ...

    async def close_position(
        self,
        symbol: str,
        side: Side,
        *,
        client_order_id: str,
        amount: Decimal | None = None,
    ) -> OrderAck:
        """Reduce-only market close. ``amount=None`` closes the whole position."""
        ...

    async def cancel_order(
        self,
        symbol: str,
        *,
        client_order_id: str,
        exchange_order_id: str | None = None,
    ) -> None:
        """Cancel one order. Already gone is success, not an error."""
        ...

    async def cancel_all(self, symbol: str) -> None: ...

    # -- reads -------------------------------------------------------------

    async def fetch_order(
        self,
        symbol: str,
        *,
        client_order_id: str,
        exchange_order_id: str | None = None,
    ) -> OrderSnapshot: ...

    async def find_order_by_client_id(
        self, symbol: str, client_order_id: str
    ) -> OrderSnapshot | None:
        """Resolve an order by *our* id, returning ``None`` if the venue has none.

        This is the ambiguous-timeout recovery path, and it is separate from
        :meth:`fetch_order` because "the venue never saw it" is an answer here
        and an error there. On a venue without
        :attr:`Capabilities.fetch_order_by_client_id` this sweeps the order
        lists, so it is expensive -- call it once per unknown order, not on a
        timer.
        """
        ...

    async def fetch_open_orders(self, symbol: str | None = None) -> Sequence[OrderSnapshot]: ...

    async def fetch_my_trades(
        self, symbol: str | None = None, since: datetime | None = None
    ) -> Sequence[FillSnapshot]: ...

    # -- streams -----------------------------------------------------------

    def stream_orders(self) -> AsyncIterator[OrderSnapshot]: ...

    def stream_fills(self) -> AsyncIterator[FillSnapshot]: ...

    def stream_positions(self) -> AsyncIterator[PositionSnapshot]: ...

    def stream_balance(self) -> AsyncIterator[Balance]: ...
