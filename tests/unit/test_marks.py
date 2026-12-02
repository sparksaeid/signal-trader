"""Last-known prices, and the staleness rule that is the whole point.

A mark exists so a position can show unrealized P&L without a REST handler
calling the venue. The danger in that trade is obvious once stated: a cached
price is a price that can be old, and an old price rendered as a live one is
what somebody closes a position against.

So the tests here are mostly about *refusing* to answer.
"""

from __future__ import annotations

import time
from decimal import Decimal

import pytest

from src.api.hub import Hub
from src.domain.enums import Side
from src.exchanges.models import PositionSnapshot
from src.trading.marks import FRESH_SECONDS, Mark, Marks
from src.trading.streams import StreamSupervisor

pytestmark = pytest.mark.unit


class TestRecording:
    def test_it_keeps_the_newest_per_symbol(self) -> None:
        marks = Marks()
        marks.record("BTC/USDT:USDT", Decimal(70000))
        marks.record("BTC/USDT:USDT", Decimal(71000))

        found = marks.fresh("BTC/USDT:USDT")
        assert found is not None
        assert found.price == Decimal(71000)
        assert len(marks) == 1

    def test_symbols_do_not_collide(self) -> None:
        marks = Marks()
        marks.record("BTC/USDT:USDT", Decimal(70000))
        marks.record("ETH/USDT:USDT", Decimal(3000))
        assert marks.symbols() == ["BTC/USDT:USDT", "ETH/USDT:USDT"]

    def test_unrealized_pnl_travels_with_the_price(self) -> None:
        """Both come from the same venue frame. Splitting them across two caches
        would let a screen pair a new price with an old profit."""
        marks = Marks()
        marks.record("BTC/USDT:USDT", Decimal(71000), Decimal("41.2"))

        found = marks.fresh("BTC/USDT:USDT")
        assert found is not None
        assert found.unrealized_pnl == Decimal("41.2")

    def test_a_venue_that_sends_no_pnl_still_gives_a_price(self) -> None:
        """Not every venue reports unrealized P&L on a position frame, and a
        price with no profit attached is still worth showing."""
        marks = Marks()
        marks.record("BTC/USDT:USDT", Decimal(71000))
        found = marks.fresh("BTC/USDT:USDT")
        assert found is not None
        assert found.unrealized_pnl is None

    def test_the_cache_keeps_what_kind_of_price_it_is(self) -> None:
        marks = Marks()
        marks.record("BTC/USDT:USDT", Decimal(71000), source="last")
        found = marks.fresh("BTC/USDT:USDT")
        assert found is not None
        assert found.source == "last"


class Clock:
    """A monotonic clock that only moves when a test says so.

    Sleeping past the cutoff was the old way, and it tested the operating
    system: Windows advances ``time.monotonic`` in ~15.6 ms steps, so a 60 ms
    sleep against a 50 ms cutoff fell on either side of it run to run. This
    moves the clock by an exact amount and the assertions become about the rule.
    """

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestStaleness:
    def test_a_symbol_never_seen_is_none(self) -> None:
        assert Marks().fresh("BTC/USDT:USDT") is None

    def test_an_old_mark_is_refused_rather_than_flagged(self) -> None:
        """``None`` rather than the stale value with a flag beside it.

        A flag is something a caller can fail to read, and the failure mode is a
        four-minute-old price rendered as live. Refusing to answer cannot be
        misread.
        """
        clock = Clock()
        marks = Marks(cutoff=20.0, clock=clock)
        marks.record("BTC/USDT:USDT", Decimal(70000))
        assert marks.fresh("BTC/USDT:USDT") is not None

        clock.advance(20.001)
        assert marks.fresh("BTC/USDT:USDT") is None

    def test_a_mark_exactly_at_the_cutoff_is_still_fresh(self) -> None:
        """The boundary, which a sleep could never land on exactly.

        ``<=`` rather than ``<``: a push that arrives at the cutoff to the
        microsecond is the last good one, not the first bad one.
        """
        clock = Clock()
        marks = Marks(cutoff=20.0, clock=clock)
        marks.record("BTC/USDT:USDT", Decimal(70000))

        clock.advance(20.0)
        assert marks.fresh("BTC/USDT:USDT") is not None

    def test_the_stale_value_is_still_readable_for_diagnostics(self) -> None:
        """ "There is no price" and "the price stopped arriving four minutes ago"
        are different problems, and an operator needs to tell them apart."""
        clock = Clock()
        marks = Marks(cutoff=20.0, clock=clock)
        marks.record("BTC/USDT:USDT", Decimal(70000))
        clock.advance(240.0)

        assert marks.fresh("BTC/USDT:USDT") is None
        held = marks.get("BTC/USDT:USDT")
        assert held is not None
        assert held.price == Decimal(70000)
        assert held.age(now=clock.now) == pytest.approx(240.0)

    def test_a_fresh_push_revives_a_stale_symbol(self) -> None:
        clock = Clock()
        marks = Marks(cutoff=20.0, clock=clock)
        marks.record("BTC/USDT:USDT", Decimal(70000))
        clock.advance(60.0)
        assert marks.fresh("BTC/USDT:USDT") is None

        marks.record("BTC/USDT:USDT", Decimal(71000))
        revived = marks.fresh("BTC/USDT:USDT")
        assert revived is not None
        assert revived.price == Decimal(71000)

    def test_the_default_cutoff_survives_a_missed_push_or_two(self) -> None:
        """A venue sending every few seconds should not blank the screen because
        one frame was late."""
        assert FRESH_SECONDS >= 10

    def test_age_is_measured_on_the_monotonic_clock(self) -> None:
        """Not the wall clock. An NTP correction mid-session must not make a
        live price look four hours old, or an old one look current."""
        mark = Mark(
            symbol="BTC/USDT:USDT",
            price=Decimal(70000),
            unrealized_pnl=None,
            at=time.monotonic(),
        )
        assert mark.age() >= 0
        assert mark.is_fresh()


class TestPublishing:
    """The throttle, exercised on the real method rather than a copy of it.

    The supervisor is built with ``__new__`` and three attributes because
    nothing in the price path touches a database, a pool or an adapter --
    requiring those fixtures to test a rate limiter would be requiring a
    database to test arithmetic.
    """

    def _make(self, hub: Hub | None, marks: Marks) -> StreamSupervisor:
        supervisor = StreamSupervisor.__new__(StreamSupervisor)
        supervisor._marks = marks
        supervisor._hub = hub
        supervisor._last_price = {}
        return supervisor

    def _frame(
        self,
        price: str | None = "70000",
        pnl: str | None = "5",
        symbol: str = "BTC/USDT:USDT",
    ) -> PositionSnapshot:
        return PositionSnapshot(
            symbol=symbol,
            side=Side.LONG,
            contracts=Decimal("0.1"),
            mark_price=Decimal(price) if price is not None else None,
            unrealized_pnl=Decimal(pnl) if pnl is not None else None,
        )

    @pytest.mark.asyncio
    async def test_the_cache_takes_every_frame_and_the_socket_does_not(self) -> None:
        """The right way round.

        The cache is what a screen reads when it opens, so it holds the newest
        value the venue sent. The socket is a stream a person is watching, and
        does not benefit from more than a few frames a second -- forwarding each
        one would spend a phone's battery redrawing a digit nobody read.
        """
        hub, marks = Hub(), Marks()
        supervisor = self._make(hub, marks)

        for price in ("70000", "70010", "70020", "70030"):
            supervisor._publish_price(self._frame(price))

        held = marks.fresh("BTC/USDT:USDT")
        assert held is not None
        assert held.price == Decimal(70030), "the cache holds the newest"
        assert hub.seq == 1, "the socket got one of the four"

    @pytest.mark.asyncio
    async def test_two_symbols_do_not_rate_limit_each_other(self) -> None:
        """Two positions moving at once are two things the owner is watching.
        A global throttle would let the busier one starve the other."""
        hub, marks = Hub(), Marks()
        supervisor = self._make(hub, marks)

        supervisor._publish_price(self._frame(symbol="BTC/USDT:USDT"))
        supervisor._publish_price(self._frame("3000", symbol="ETH/USDT:USDT"))

        assert hub.seq == 2

    @pytest.mark.asyncio
    async def test_a_frame_with_no_price_leaves_the_cache_alone(self) -> None:
        """Some venues send a position frame carrying no mark. Recording the
        ``None`` would blank a good cached price."""
        hub, marks = Hub(), Marks()
        supervisor = self._make(hub, marks)

        supervisor._publish_price(self._frame("70000"))
        supervisor._publish_price(self._frame(price=None))

        held = marks.fresh("BTC/USDT:USDT")
        assert held is not None and held.price == Decimal(70000)
        assert hub.seq == 1, "and nothing was forwarded for it"

    @pytest.mark.asyncio
    async def test_the_frame_carries_what_a_card_needs(self) -> None:
        hub, marks = Hub(), Marks()
        self._make(hub, marks)._publish_price(self._frame("70500", "41.2"))

        event = hub.replay(0)[0][0]
        assert event.type == "price.update"
        assert event.data["symbol"] == "BTC/USDT:USDT"
        assert event.data["mark"] == "70500"
        assert event.data["price_source"] == "mark"
        assert event.data["last"] is None
        assert event.data["venue_mark"] == "70500"
        assert event.data["unrealized_pnl"] == "41.2"

    @pytest.mark.asyncio
    async def test_it_works_with_no_hub_attached(self) -> None:
        """The execution tests drive the streams with no API. A price path that
        required one would be a path that could not be tested without one."""
        marks = Marks()
        self._make(None, marks)._publish_price(self._frame("70000"))
        assert marks.fresh("BTC/USDT:USDT") is not None
