"""The last price the venue told us, per symbol.

**Why this exists rather than a REST call.** A position's unrealized P&L needs a
mark, and a mark is a call to the exchange. Putting that call inside
``GET /system/state`` would make the dashboard fan out to BingX once per open
symbol and time out whenever BingX is slow -- on the exact screen the owner
opens *because* something is worrying them. So no REST handler ever asks for a
price. It reads what the venue already pushed.

**Nothing here polls.** The positions stream carries ``mark_price`` and
``unrealized_pnl`` in every frame; before this they were logged at debug level
and discarded. This keeps the newest one so a screen opening cold can paint a
number immediately, instead of showing nothing until the next frame happens to
arrive.

**A stale mark is worse than no mark, so staleness is explicit.** A price from
four minutes ago rendered as if it were live is how somebody closes a position
against a number that has moved. Every read carries the age, and
:meth:`Marks.fresh` refuses anything past the cutoff rather than letting the
caller forget to check.

In memory, deliberately. It is a cache of something the venue is continuously
resending; persisting it would mean a restart could serve a price from before
the restart, which is precisely the value that must not survive.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

#: Older than this and a mark is not shown as a live price. Roughly three
#: missed pushes on a venue that sends one every few seconds -- long enough to
#: survive a hiccup, short enough that nobody trades on it.
FRESH_SECONDS = 20.0


@dataclass(frozen=True, slots=True)
class Mark:
    """One symbol's last known price, and when it arrived."""

    symbol: str
    price: Decimal
    unrealized_pnl: Decimal | None
    at: float
    #: What ``price`` means.  The UI must not call a fallback mark the last
    #: trade, especially on BingX demo where the two books visibly differ.
    source: str = "mark"

    def age(self, now: float | None = None) -> float:
        return (now if now is not None else time.monotonic()) - self.at

    def is_fresh(self, now: float | None = None, cutoff: float = FRESH_SECONDS) -> bool:
        return self.age(now) <= cutoff


class Marks:
    """Last-known prices, written by the streams and read by the API.

    A plain dict behind a small interface rather than a dict passed around: the
    freshness rule is the whole value of this class, and a bare dict would let
    every caller forget it in a different way.
    """

    def __init__(
        self, *, cutoff: float = FRESH_SECONDS, clock: Callable[[], float] = time.monotonic
    ) -> None:
        """
        ``clock`` exists for the tests, and it earns its place.

        The staleness rule was covered by sleeping just past the cutoff, which
        on Windows measures the scheduler rather than this class: the monotonic
        clock ticks about every 15.6 ms, so a 60 ms sleep against a 50 ms cutoff
        lands on either side of it depending on the machine's mood. Those tests
        failed in two different places on two consecutive runs. A clock that can
        be moved by hand tests the actual rule, in no time at all.
        """
        self._cutoff = cutoff
        self._clock = clock
        self._marks: dict[str | int, Mark] = {}

    def record(
        self,
        symbol: str,
        price: Decimal,
        unrealized_pnl: Decimal | None = None,
        *,
        source: str = "mark",
        key: str | int | None = None,
    ) -> Mark:
        """Store a mark under ``key``, or the symbol when no key is given.

        A position's open P&L belongs to that position, not to every position in
        the same symbol. The mark poll passes the trade id as the key so two
        EURAUD positions on one account keep their own figures; a pending entry
        has no trade id and stays keyed by symbol.
        """
        mark = Mark(
            symbol=symbol,
            price=price,
            unrealized_pnl=unrealized_pnl,
            at=self._clock(),
            source=source,
        )
        self._marks[key if key is not None else symbol] = mark
        return mark

    def get(self, key: str | int) -> Mark | None:
        """Whatever is held, fresh or not. For diagnostics."""
        return self._marks.get(key)

    def fresh(self, key: str | int) -> Mark | None:
        """The mark, only if it is recent enough to show as a price.

        ``None`` for a stale one rather than the stale value with a flag: a flag
        is something a caller can fail to read, and the failure mode is a price
        from four minutes ago rendered as if it were live.
        """
        mark = self._marks.get(key)
        if mark is None or not mark.is_fresh(now=self._clock(), cutoff=self._cutoff):
            return None
        return mark

    def __len__(self) -> int:
        return len(self._marks)

    def symbols(self) -> list[str]:
        return sorted({mark.symbol for mark in self._marks.values()})


__all__ = ["FRESH_SECONDS", "Mark", "Marks"]
