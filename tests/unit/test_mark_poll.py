"""Prices for what nothing is pushing.

BingX's account socket sends a position when the position changes and is silent
in between, so on the client's demo account an open BTC long produced no price
frame in thirty seconds and every card read an open P&L of 0.00. The poll fills
that gap; these tests hold the parts of it that are arithmetic rather than I/O.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import pytest

from src.api.hub import Hub
from src.domain.enums import Side
from src.exchanges.errors import TransientExchangeError
from src.exchanges.models import PositionSnapshot
from src.trading.marks import Marks
from src.trading.streams import StreamSupervisor

pytestmark = pytest.mark.unit

BTC = "BTC/USDT:USDT"
ETH = "ETH/USDT:USDT"


class _Trade:
    def __init__(
        self,
        account_id: int,
        symbol: str,
        *,
        trade_id: int | None = None,
        ticket: str | None = None,
    ) -> None:
        self.exchange_account_id = account_id
        self.symbol = symbol
        self.id = trade_id
        self.exchange_position_id = ticket


class _Trades:
    def __init__(self, rows: Sequence[_Trade]) -> None:
        self._rows = rows

    async def page(self, **_kwargs: Any) -> Sequence[_Trade]:
        return self._rows


class _Uow:
    def __init__(self, rows: Sequence[_Trade]) -> None:
        self.trades = _Trades(rows)

    async def __aenter__(self) -> _Uow:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        return None


class _Factory:
    def __init__(self, rows: Sequence[_Trade]) -> None:
        self._rows = rows

    def read_only(self) -> _Uow:
        return _Uow(self._rows)


class _Adapter:
    code = "bingx"

    def __init__(self, positions: Sequence[PositionSnapshot], marks: dict[str, Decimal]) -> None:
        self._positions = positions
        self._marks = marks
        self.position_reads = 0
        self.ticker_reads: list[str] = []

    async def fetch_positions(self, symbols: Sequence[str] | None = None) -> Sequence[Any]:
        self.position_reads += 1
        return self._positions

    async def mark_price(self, symbol: str) -> Decimal:
        self.ticker_reads.append(symbol)
        if symbol not in self._marks:
            raise TransientExchangeError("no price", venue="bingx", symbol=symbol)
        return self._marks[symbol]


class _Pool:
    def __init__(self, adapters: dict[int, _Adapter]) -> None:
        self._adapters = adapters

    def find(self, account_id: int) -> _Adapter | None:
        return self._adapters.get(account_id)


def _position(symbol: str, mark: str, pnl: str) -> PositionSnapshot:
    return PositionSnapshot(
        symbol=symbol,
        side=Side.LONG,
        contracts=Decimal("0.5"),
        entry_price=Decimal("77305"),
        mark_price=Decimal(mark),
        unrealized_pnl=Decimal(pnl),
    )


def _supervisor(rows: Sequence[_Trade], adapters: dict[int, _Adapter], hub: Hub, marks: Marks):
    supervisor = StreamSupervisor.__new__(StreamSupervisor)
    supervisor._uow = _Factory(rows)  # type: ignore[assignment]
    supervisor._adapters = _Pool(adapters)  # type: ignore[assignment]
    supervisor._marks = marks
    supervisor._hub = hub
    supervisor._last_price = {}
    return supervisor


@pytest.mark.asyncio
async def test_an_open_position_gets_its_price_and_pnl_from_one_read() -> None:
    hub, marks = Hub(), Marks()
    adapter = _Adapter([_position(BTC, "77400", "47.8")], {})
    await _supervisor([_Trade(1, BTC)], {1: adapter}, hub, marks)._poll_once()

    held = marks.fresh(BTC)
    assert held is not None and held.price == Decimal("77400")
    assert held.unrealized_pnl == Decimal("47.8")
    assert adapter.position_reads == 1
    assert adapter.ticker_reads == [], "a symbol with a position needs no ticker"
    assert hub.replay(0)[0][0].data["unrealized_pnl"] == "47.8"


@pytest.mark.asyncio
async def test_a_resting_entry_gets_a_bare_price() -> None:
    hub, marks = Hub(), Marks()
    adapter = _Adapter([], {ETH: Decimal("2514.45")})
    await _supervisor([_Trade(1, ETH)], {1: adapter}, hub, marks)._poll_once()

    held = marks.fresh(ETH)
    assert held is not None and held.price == Decimal("2514.45")
    event = hub.replay(0)[0][0]
    assert event.type == "price.update"
    assert event.data["unrealized_pnl"] is None


@pytest.mark.asyncio
async def test_nothing_is_asked_while_nothing_is_live() -> None:
    hub, marks = Hub(), Marks()
    adapter = _Adapter([], {BTC: Decimal("77400")})
    await _supervisor([], {1: adapter}, hub, marks)._poll_once()

    assert adapter.position_reads == 0
    assert adapter.ticker_reads == []
    assert hub.seq == 0


@pytest.mark.asyncio
async def test_a_price_the_venue_will_not_give_is_skipped_not_fatal() -> None:
    hub, marks = Hub(), Marks()
    adapter = _Adapter([], {ETH: Decimal("2514.45")})
    rows = [_Trade(1, "DOGE/USDT:USDT"), _Trade(1, ETH)]
    await _supervisor(rows, {1: adapter}, hub, marks)._poll_once()

    assert marks.fresh(ETH) is not None
    assert marks.fresh("DOGE/USDT:USDT") is None


class _ChartAdapter(_Adapter):
    """A venue that also reports the last traded price."""

    def __init__(self, positions, marks, last: dict[str, Decimal]) -> None:
        super().__init__(positions, marks)
        self._last = last

    async def last_price(self, symbol: str) -> Decimal:
        if symbol not in self._last:
            raise TransientExchangeError("no last", venue="bingx", symbol=symbol)
        return self._last[symbol]


class _Mt5Adapter(_Adapter):
    code = "mt5"


@pytest.mark.asyncio
async def test_the_price_shown_is_the_last_trade_and_the_pnl_follows_it() -> None:
    """The client compared the card with TradingView, which draws trades.

    The mark is not a number any chart shows. The open result is taken at the
    same price so the two figures on the card agree.
    """
    hub, marks = Hub(), Marks()
    adapter = _ChartAdapter([_position(BTC, "77400", "47.5")], {}, {BTC: Decimal("77405")})
    await _supervisor([_Trade(1, BTC)], {1: adapter}, hub, marks)._poll_once()

    held = marks.fresh(BTC)
    assert held is not None and held.price == Decimal("77405")
    assert held.source == "last"
    assert held.unrealized_pnl == Decimal("50.0")  # (77405 - 77305) * 0.5
    event = hub.replay(0)[0][0]
    assert event.data["last"] == "77405"
    assert event.data["venue_mark"] == "77400"
    assert event.data["price_source"] == "last"


@pytest.mark.asyncio
async def test_a_resting_entry_is_priced_at_the_last_trade_too() -> None:
    hub, marks = Hub(), Marks()
    adapter = _ChartAdapter([], {ETH: Decimal("2514.45")}, {ETH: Decimal("2515.10")})
    await _supervisor([_Trade(1, ETH)], {1: adapter}, hub, marks)._poll_once()

    held = marks.fresh(ETH)
    assert held is not None and held.price == Decimal("2515.10")
    assert held.source == "last"
    assert adapter.ticker_reads == [], "no mark read when the last price answered"


def test_a_short_gains_when_the_price_falls() -> None:
    from src.trading.streams import at_price

    short = PositionSnapshot(
        symbol=ETH, side=Side.SHORT, contracts=Decimal(2), entry_price=Decimal(2500)
    )
    assert at_price(short, Decimal(2490)).unrealized_pnl == Decimal(20)
    assert at_price(short, Decimal(2490)).last_price == Decimal(2490)
    assert at_price(short, Decimal(2490)).mark_price is None
    assert at_price(short, None) is short


def test_mt5_lots_keep_the_venues_profit() -> None:
    """MT5 reports lots, so re-deriving from a price and 0.05 lots is wrong."""
    from src.trading.streams import at_price

    position = PositionSnapshot(
        symbol="EURUSD",
        side=Side.LONG,
        contracts=Decimal("0.05"),
        entry_price=Decimal("1.07798"),
        unrealized_pnl=Decimal("3.15"),
    )
    priced = at_price(position, Decimal("1.07861"), derive=False)
    assert priced.unrealized_pnl == Decimal("3.15")
    assert priced.last_price == Decimal("1.07861")


@pytest.mark.asyncio
async def test_two_positions_in_one_symbol_keep_their_own_pnl() -> None:
    """The mark is keyed by the trade, not the symbol.

    Aron Demo held two EURAUD positions (+7.39 and -5.41). Keyed by symbol,
    both cards showed whichever one the poll processed last.
    """
    hub, marks = Hub(), Marks()
    positions = [
        PositionSnapshot(
            symbol="EURAUD",
            side=Side.SHORT,
            contracts=Decimal("0.03"),
            entry_price=Decimal("1.6593"),
            ticket="47868460",
            mark_price=Decimal("1.65552"),
            unrealized_pnl=Decimal("7.39"),
        ),
        PositionSnapshot(
            symbol="EURAUD",
            side=Side.SHORT,
            contracts=Decimal("0.05"),
            entry_price=Decimal("1.65386"),
            ticket="47893442",
            mark_price=Decimal("1.65552"),
            unrealized_pnl=Decimal("-5.41"),
        ),
    ]
    adapter = _Mt5Adapter(positions, {})
    rows = [
        _Trade(1, "EURAUD", trade_id=103, ticket="47868460"),
        _Trade(1, "EURAUD", trade_id=115, ticket="47893442"),
    ]
    await _supervisor(rows, {1: adapter}, hub, marks)._poll_once()

    first = marks.fresh(103)
    second = marks.fresh(115)
    assert first is not None and first.unrealized_pnl == Decimal("7.39")
    assert second is not None and second.unrealized_pnl == Decimal("-5.41")
    frames = [event for event in hub.replay(0)[0] if event.type == "price.update"]
    assert {frame.data["trade_id"] for frame in frames} == {103, 115}
