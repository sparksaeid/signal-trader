"""Listening to the venue, per account, for as long as the process runs.

Four streams per account -- orders, fills, positions, balance -- each a task
that reads an async iterator and hands what it gets to
:class:`~src.trading.updates.OrderUpdates`. The consumers are deliberately thin:
everything about *what an update means* lives in one place, so a fact arriving
by WebSocket and the same fact arriving by REST cannot be interpreted
differently.

**WebSocket is the fast path; REST is the truth.** After any event that implies
a state change, a light task re-reads that one order over REST a couple of
seconds later. Both go through the same idempotent apply, so the verification
either agrees or quietly corrects -- and a dropped or reordered event stops
being a class of bug and becomes a couple of seconds of staleness.

The reference projects have no stream at all. The Binance one polls
``fetch_order`` once a second per leg, in an unbounded number of tasks: one
trade with two targets is four REST calls a second forever, ten trades is forty
and the account is rate-limited off the exchange -- which then delays the stop
placement that the same loop is responsible for. The XT one has no background
loop whatsoever, so a stop firing on the venue is invisible to it permanently.

**A stream dying is not an emergency, and it is not nothing either.** The task
returns, the supervisor restarts it with backoff, and the reconciler is what
covers the gap: anything that happened while the socket was down is found by the
next sweep. That is why the reconciler runs on a timer rather than only at
startup.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Coroutine
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any

from src.api.hub import Hub
from src.config.logging import get_logger
from src.db.models.account import BalanceSnapshot
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import ACTIVE_TRADE_STATUSES, ExchangeCode, Side
from src.exchanges.errors import ExchangeError, NotSupportedError
from src.exchanges.models import Balance, OrderSnapshot, PositionSnapshot
from src.exchanges.port import ExchangeAdapter
from src.runtime.adapters import AdapterPool
from src.trading.marks import Marks
from src.trading.updates import OrderUpdates

log = get_logger(__name__)

#: How long after a state-implying event to re-read that one order over REST.
#: Long enough for the venue to have settled, short enough that a disagreement
#: is corrected before anyone acts on it.
VERIFY_AFTER_SECONDS = 2.0

#: A balance snapshot per account at most this often. The stream reports every
#: change, including unrealised P&L ticking, and storing all of them would be a
#: row a second per account for a number nothing reads at that resolution.
BALANCE_INTERVAL_SECONDS = 60.0

#: Price frames forwarded to the Mini App, per symbol, at most this often.
#:
#: Four a second, which is the rate the phase-7 plan specifies and is roughly
#: the fastest a person perceives as continuous. A venue can push position
#: updates far faster than that; forwarding each one would spend a phone's
#: battery redrawing a digit nobody read, and would put a websocket write on the
#: event loop for every tick of an unrealised P&L.
#:
#: Coalesced per *symbol* rather than globally: two positions moving at once are
#: two things the owner is watching, and rate-limiting them against each other
#: would make the busier one starve the other.
PRICE_INTERVAL_SECONDS = 0.25

#: How often prices are asked for, while anything is live.
#:
#: Three seconds: often enough that an open P&L reads as moving, and a single
#: positions read per account with a trade open is well inside BingX's REST
#: allowance. Nothing is asked at all while no trade is active.
MARK_POLL_SECONDS = 3.0


def at_price(
    position: PositionSnapshot, price: Decimal | None, *, derive: bool = True
) -> PositionSnapshot:
    """The position as it stands at the last traded price.

    What the owner compares against is a chart, and a chart draws trades, not
    the mark. On a venue whose ``contracts`` are base units (BingX), the open
    result is re-derived at the same price so the two numbers on a card agree.

    **MT5 reports lots, not units.** Re-deriving there multiplies a 0.05-lot
    EURUSD move by 0.05 instead of 100,000 and produced ``0.0000315`` for a
    +3.15 position -- a card that read 0.00. ``derive=False`` keeps the venue's
    own ``profit``, which is the figure that settles, and only updates the
    last-traded price used for the chart.
    """
    if price is None:
        return position
    if not derive:
        return replace(position, last_price=price)
    if position.entry_price is None:
        return position
    direction = Decimal(1) if position.side is Side.LONG else Decimal(-1)
    return replace(
        position,
        last_price=price,
        unrealized_pnl=(price - position.entry_price) * position.contracts * direction,
    )


@dataclass(slots=True)
class StreamStats:
    """Counters an operator can look at to see whether a socket is alive."""

    orders: int = 0
    fills: int = 0
    positions: int = 0
    balances: int = 0
    errors: int = 0


class StreamSupervisor:
    """Every stream for every account, as supervised tasks.

    One instance for the process. :meth:`tasks` hands the runtime a named
    coroutine per stream, so a socket that keeps dropping is visible as *that*
    task restarting rather than as the whole engine cycling.
    """

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        adapters: AdapterPool,
        updates: OrderUpdates,
        *,
        verify_after: float = VERIFY_AFTER_SECONDS,
        marks: Marks | None = None,
        hub: Hub | None = None,
    ) -> None:
        self._uow = uow_factory
        self._adapters = adapters
        self._updates = updates
        self._verify_after = verify_after
        self._verifying: set[str] = set()
        self._verify_slots: dict[int, asyncio.Semaphore] = {}
        self._last_balance: dict[int, float] = {}
        #: Last-known prices, so a screen opening cold paints a number instead
        #: of waiting for the next frame to happen to arrive.
        self._marks = marks
        #: Where price frames go. Optional: the execution tests drive this class
        #: with no API attached, and a stream that required one would be a
        #: stream that could not be tested without one.
        self._hub = hub
        self._last_price: dict[str | int, float] = {}
        self.stats: dict[int, StreamStats] = {}

    # ------------------------------------------------------------------ api

    def tasks(self) -> list[tuple[str, Callable[[], Coroutine[Any, Any, None]]]]:
        """One named task per (account, stream) the venue actually supports.

        A venue without ``watchPositions`` is not a problem here: order and fill
        events are enough to know what a position is, and
        ``Capabilities.can_stream_positions`` is what tells the reconciler to
        lean on REST more heavily for that account.
        """
        made: list[tuple[str, Callable[[], Coroutine[Any, Any, None]]]] = []
        for account_id, adapter in self._adapters:
            self.stats.setdefault(account_id, StreamStats())
            label = self._adapters.label(account_id)
            caps = adapter.capabilities
            for name, supported, run in (
                ("orders", caps.watch_orders, self._orders),
                ("fills", caps.watch_my_trades, self._fills),
                ("positions", caps.watch_positions, self._positions),
                ("balance", caps.watch_balance, self._balance),
            ):
                if not supported:
                    log.info("streams.unsupported", account=label, stream=name)
                    continue
                made.append(
                    (
                        f"stream:{label}:{name}",
                        self._bind(run, account_id, adapter),
                    )
                )
        return made

    def _bind(
        self,
        run: Callable[[int, ExchangeAdapter], Coroutine[Any, Any, None]],
        account_id: int,
        adapter: ExchangeAdapter,
    ) -> Callable[[], Coroutine[Any, Any, None]]:
        async def start() -> None:
            await run(account_id, adapter)

        return start

    # -------------------------------------------------------------- streams

    async def _orders(self, account_id: int, adapter: ExchangeAdapter) -> None:
        async for snapshot in self._read(adapter.stream_orders(), account_id, "orders"):
            self.stats[account_id].orders += 1
            result = await self._updates.on_order(account_id, snapshot)
            if result.recognised and snapshot.client_order_id is not None:
                self._schedule_verification(account_id, adapter, snapshot)

    async def _fills(self, account_id: int, adapter: ExchangeAdapter) -> None:
        async for snapshot in self._read(adapter.stream_fills(), account_id, "fills"):
            self.stats[account_id].fills += 1
            await self._updates.on_fill(account_id, snapshot)

    async def _positions(self, account_id: int, adapter: ExchangeAdapter) -> None:
        """Positions are watched, forwarded, and still not written.

        The venue's position remains a *derived* fact -- our own orders and
        fills are the primary record, and reconciling the two is the
        reconciler's job against REST, which is the truth. Nothing here writes a
        row and that has not changed.

        What has changed is that the frame is no longer thrown away. It carries
        ``mark_price`` and ``unrealized_pnl``, which is the only live price this
        system has and the reason no REST handler ever calls the venue for one.
        It goes two places: a cache a cold screen can paint from immediately,
        and the websocket, throttled.
        """
        async for snapshot in self._read(adapter.stream_positions(), account_id, "positions"):
            self.stats[account_id].positions += 1
            self._publish_price(snapshot)
            log.debug(
                "streams.position",
                account_id=account_id,
                symbol=snapshot.symbol,
                side=snapshot.side.value,
                contracts=str(snapshot.contracts),
            )

    def _publish_price(self, snapshot: PositionSnapshot, *, trade_id: int | None = None) -> None:
        """Record the mark, and forward it at most four times a second.

        The cache is written on *every* frame and the socket is written on some
        of them, which is the right way round: the cache is what a screen reads
        when it opens, so it should hold the newest value the venue sent, while
        the socket is a stream a person is watching and does not benefit from
        more than a few frames a second.

        ``trade_id`` keys the cache and the frame. Two positions in one symbol
        on one account are two different open results; keying them by symbol
        made both cards show whichever one the venue reported last.

        Synchronous, and never awaits. This runs inside the read loop of a
        venue socket; making it async would put a fan-out between two frames
        from the exchange.
        """
        price = snapshot.last_price or snapshot.mark_price
        if price is None:
            return
        source = "last" if snapshot.last_price is not None else "mark"
        key: str | int = trade_id if trade_id is not None else snapshot.symbol
        if self._marks is not None:
            self._marks.record(
                snapshot.symbol,
                price,
                snapshot.unrealized_pnl,
                source=source,
                key=key,
            )
        if self._hub is None:
            return

        now = asyncio.get_running_loop().time()
        if now - self._last_price.get(key, 0.0) < PRICE_INTERVAL_SECONDS:
            return
        self._last_price[key] = now

        self._hub.publish(
            "price.update",
            {
                "symbol": snapshot.symbol,
                "trade_id": trade_id,
                # ``mark`` stays as the display-price compatibility field for
                # an older Mini App.  New clients read the source and the two
                # explicit values, so a fallback can never masquerade as last.
                "mark": str(price),
                "last": str(snapshot.last_price) if snapshot.last_price is not None else None,
                "venue_mark": (
                    str(snapshot.mark_price) if snapshot.mark_price is not None else None
                ),
                "price_source": source,
                "unrealized_pnl": (
                    str(snapshot.unrealized_pnl) if snapshot.unrealized_pnl is not None else None
                ),
                "contracts": str(snapshot.contracts),
            },
            owner_id=getattr(getattr(self, "_uow", None), "owner_id", 0) or 0,
        )

    async def poll_marks(self, interval: float = MARK_POLL_SECONDS) -> None:
        """Ask for the prices nothing is pushing, for as long as anything is live.

        **The positions socket does not carry a ticking price on BingX.** Its
        account stream sends a position when the *position* changes -- a fill, a
        close -- and is silent in between, so `_positions` above never ran while
        a trade was simply open. Listened to on the demo account for thirty
        seconds with a BTC long open: not one ``price.update`` frame. Every card
        showed an open P&L of 0.00 and a live price that never moved.

        So this polls, and only for what is live: one positions read per account
        that has an active trade, which carries mark and unrealised P&L together,
        and one ticker read per symbol still waiting on an entry. Nothing is
        asked while nothing is open. The frames go through the same cache and the
        same throttle as a pushed one, so a venue whose socket *does* tick simply
        gets there first.
        """
        log.info("streams.mark_poll_started", interval_seconds=interval)
        while True:
            await asyncio.sleep(interval)
            try:
                await self._poll_once()
            except Exception as exc:  # a poll is advisory; the next one tries again
                log.warning("streams.mark_poll_failed", error=str(exc))

    async def _poll_once(self) -> None:
        async with self._uow.read_only() as uow:
            rows = await uow.trades.page(statuses=ACTIVE_TRADE_STATUSES, limit=200)
            wanted: dict[int, set[str]] = {}
            # The venue's ticket is the only thing that tells two positions in
            # one symbol apart. `trade_id` keys the mark and the frame; a row
            # without a ticket (a resting entry) falls back to the symbol.
            tickets: dict[tuple[int, str], int] = {}
            for trade in rows:
                account = int(trade.exchange_account_id)
                wanted.setdefault(account, set()).add(trade.symbol)
                ticket = getattr(trade, "exchange_position_id", None)
                trade_id = getattr(trade, "id", None)
                if ticket and trade_id is not None:
                    tickets[(account, str(ticket))] = int(trade_id)
        for account_id, symbols in wanted.items():
            adapter = self._adapters.find(account_id)
            if adapter is None:
                continue
            priced: set[str] = set()
            try:
                for position in await adapter.fetch_positions(sorted(symbols)):
                    last = await self._last(adapter, position.symbol)
                    trade_id = (
                        tickets.get((account_id, str(position.ticket))) if position.ticket else None
                    )
                    self._publish_price(
                        at_price(
                            position,
                            last,
                            derive=adapter.code != ExchangeCode.MT5.value,
                        ),
                        trade_id=trade_id,
                    )
                    priced.add(position.symbol)
            except ExchangeError as exc:
                log.debug("streams.mark_poll_positions", account_id=account_id, error=str(exc))
            for symbol in sorted(symbols - priced):
                price = await self._last(adapter, symbol)
                source = "last"
                if price is None:
                    try:
                        price = await adapter.mark_price(symbol)
                        source = "mark"
                    except ExchangeError:
                        continue
                self._publish_mark(symbol, price, source=source)

    @staticmethod
    async def _last(adapter: ExchangeAdapter, symbol: str) -> Decimal | None:
        try:
            return await adapter.last_price(symbol)
        except (ExchangeError, AttributeError, NotImplementedError):
            return None

    def _publish_mark(self, symbol: str, mark: Decimal, *, source: str = "mark") -> None:
        """A bare price, for a symbol with no position yet -- a resting entry."""
        if self._marks is not None:
            self._marks.record(symbol, mark, None, source=source)
        if self._hub is None:
            return
        now = asyncio.get_running_loop().time()
        if now - self._last_price.get(symbol, 0.0) < PRICE_INTERVAL_SECONDS:
            return
        self._last_price[symbol] = now
        self._hub.publish(
            "price.update",
            {
                "symbol": symbol,
                "trade_id": None,
                "mark": str(mark),
                "last": str(mark) if source == "last" else None,
                "venue_mark": str(mark) if source == "mark" else None,
                "price_source": source,
                "unrealized_pnl": None,
                "contracts": "0",
            },
            owner_id=getattr(getattr(self, "_uow", None), "owner_id", 0) or 0,
        )

    async def _balance(self, account_id: int, adapter: ExchangeAdapter) -> None:
        async for balance in self._read(adapter.stream_balance(), account_id, "balance"):
            self.stats[account_id].balances += 1
            await self._store_balance(account_id, balance)

    async def _read(
        self, stream: AsyncIterator[Any], account_id: int, name: str
    ) -> AsyncIterator[Any]:
        """Iterate a stream, turning a venue error into a clean end of task.

        Returning lets the supervisor restart with backoff, and lets the
        reconciler cover whatever was missed. Raising through would work too and
        would be noisier for a condition that is ordinary -- a socket drops.
        """
        log.info("streams.listening", account_id=account_id, stream=name)
        try:
            async for item in stream:
                yield item
        except NotSupportedError:
            log.info("streams.unsupported", account_id=account_id, stream=name)
        except ExchangeError as exc:
            self.stats[account_id].errors += 1
            log.warning("streams.dropped", account_id=account_id, stream=name, error=str(exc))
        finally:
            log.info("streams.stopped", account_id=account_id, stream=name)

    # --------------------------------------------------------- verification

    def _schedule_verification(
        self, account_id: int, adapter: ExchangeAdapter, snapshot: OrderSnapshot
    ) -> None:
        """Re-read one order over REST, shortly.

        One task per order, not per timer, and never two for the same order at
        once -- an order that reports several events in quick succession should
        cost one verification, not one each.
        """
        client_order_id = snapshot.client_order_id
        if client_order_id is None or client_order_id in self._verifying:
            return
        self._verifying.add(client_order_id)
        task = asyncio.create_task(
            self._verify(
                account_id, adapter, snapshot.symbol, client_order_id, snapshot.exchange_order_id
            ),
            name=f"verify:{client_order_id}",
        )
        # Held only by the event loop otherwise, and a task nobody holds can be
        # garbage-collected mid-await.
        task.add_done_callback(lambda _t: self._verifying.discard(client_order_id))

    async def _verify(
        self,
        account_id: int,
        adapter: ExchangeAdapter,
        symbol: str,
        client_order_id: str,
        exchange_order_id: str | None = None,
    ) -> None:
        await asyncio.sleep(self._verify_after)
        # One at a time per account, and by the venue's own id when the event
        # carried it. A stop and three targets re-placed together used to verify
        # all at once, and on BingX a lookup by *our* id sweeps the open, closed
        # and cancelled lists -- three reads each. Eight orders at once was
        # twenty-four reads in a second or two, which is how the demo account
        # earned itself a five-minute ban.
        slot = self._verify_slots.setdefault(account_id, asyncio.Semaphore(1))
        async with slot:
            try:
                snapshot = await adapter.fetch_order(
                    symbol, client_order_id=client_order_id, exchange_order_id=exchange_order_id
                )
            except ExchangeError as exc:
                log.info(
                    "streams.verify_failed",
                    account_id=account_id,
                    client_order_id=client_order_id,
                    error=str(exc),
                )
                return
        await self._updates.on_order(account_id, snapshot)

    # -------------------------------------------------------------- balance

    async def _store_balance(self, account_id: int, balance: Balance) -> None:
        loop = asyncio.get_running_loop()
        last = self._last_balance.get(account_id, 0.0)
        if loop.time() - last < BALANCE_INTERVAL_SECONDS:
            return
        self._last_balance[account_id] = loop.time()

        async with self._uow() as uow:
            uow.session.add(
                BalanceSnapshot(
                    owner_id=uow.owner_id,
                    exchange_account_id=account_id,
                    asset=balance.settle_asset,
                    free=balance.free,
                    used=balance.used,
                    total=balance.total,
                    equity_usd=balance.equity,
                )
            )
        log.debug(
            "streams.balance",
            account_id=account_id,
            asset=balance.settle_asset,
            total=str(balance.total),
        )


def unrealized(position: PositionSnapshot) -> Decimal:
    """A position's open P&L, or zero when the venue does not report one."""
    return position.unrealized_pnl if position.unrealized_pnl is not None else Decimal(0)


__all__ = [
    "BALANCE_INTERVAL_SECONDS",
    "VERIFY_AFTER_SECONDS",
    "StreamStats",
    "StreamSupervisor",
    "unrealized",
]
