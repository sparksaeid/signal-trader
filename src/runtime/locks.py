"""Per-key async locks, so two coroutines cannot work on one position at once.

The database already makes the dangerous version of this impossible: the partial
unique index on ``trade`` means two concurrent signals for the same
(account, symbol, side) cannot both open, and the ``daily_stat`` row is taken
``FOR UPDATE`` before any gate is evaluated. Those are the guarantees, and they
hold across processes and across restarts.

This is the cheaper layer above them, and it exists for a different reason: an
in-process collision resolved by an ``IntegrityError`` is *correct* but costs a
rolled-back transaction and produces a confusing log line, and -- worse -- two
coroutines racing to place the take-profit ladder for the same trade would both
read "no legs yet" and both place one. That second case is not covered by any
constraint, because both ladders are legitimate rows.

So: one lock per key, created on first use, and deliberately **never evicted**.
An eviction policy would have to prove that nothing holds the lock it is
removing, which is the same problem again; a few thousand tiny objects on a
long-running process is not worth that risk. The keys are bounded by the number
of (account, symbol) pairs the owner ever trades.

**The lock is reentrant within one task, and it has to be.** ``Closer.close``
takes ``trade_key`` and then -- still holding it -- resizes the protection
through ``BracketManager.sync``, which takes the same key. With a plain
``asyncio.Lock`` that is a permanent hang: the close never returns, and because
``hold`` has no timeout the lock is never released, so every later operation on
that (account, symbol) queues behind it forever. One process restart is the only
exit. It survived review because ``application.py`` shares one ``KeyedLocks``
between the closer and the bracket manager while the test fixtures each built
their own, so the suite ran a wiring production does not have.

Reentrancy is the honest fix rather than moving the ``sync`` call outside the
lock, because close-then-resize is *one* operation: the module docstring in
``trading/closer.py`` says a partial close must leave a stop covering what
remains, and splitting the two opens a window where the position is half closed
and its stop is still sized for the whole. What the lock exists to prevent is
two **tasks** touching one position at once, and a task waiting on itself was
never that.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Hashable
from contextlib import asynccontextmanager

from src.config.logging import get_logger

log = get_logger(__name__)


class KeyedLocks:
    """A named mutex per key.

    ``async with locks.hold(("bingx", 3, "BTC/USDT:USDT")):`` -- any hashable
    key. The tuple form is used throughout so a key reads as what it identifies
    rather than as a string somebody has to remember the format of.
    """

    def __init__(self) -> None:
        self._locks: dict[Hashable, asyncio.Lock] = {}
        #: Which task is inside each held key, so the same task can re-enter.
        #: Only ever written by the task that owns the lock, and removed before
        #: it is released, so a key is present here exactly while it is held.
        self._owners: dict[Hashable, asyncio.Task[object]] = {}

    def __len__(self) -> int:
        return len(self._locks)

    def __bool__(self) -> bool:
        """Always true, and this is load-bearing.

        ``__len__`` above makes a *fresh* lock table -- which is every table at
        the moment it is injected -- falsy. All three components wrote
        ``self._locks = locks or KeyedLocks()``, so each one silently threw away
        the shared table `application.py` had just handed it and built a private
        one. The wiring looked right at the call site, the constructor looked
        right, and the whole cross-component layer was simply not there: the
        executor's lock did not exclude the bracket manager's, so the ladder
        race in the module docstring -- the one no constraint catches, because
        both ladders are legitimate rows -- was unguarded.

        The call sites now test ``is not None``, which is the real fix. This is
        here so the next one cannot reintroduce it: a lock table is a valid lock
        table whether or not anything has been locked yet.
        """
        return True

    def _lock_for(self, key: Hashable) -> asyncio.Lock:
        # No await between the lookup and the insert, so this is atomic under
        # asyncio's single-threaded scheduling and needs no lock of its own.
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def is_held(self, key: Hashable) -> bool:
        lock = self._locks.get(key)
        return lock is not None and lock.locked()

    @asynccontextmanager
    async def hold(self, key: Hashable) -> AsyncIterator[None]:
        """Hold the lock for ``key``, waiting as long as it takes.

        No timeout, deliberately. On the execution path waiting *is* the correct
        behaviour: a second signal for a symbol should queue behind the first
        and then see its result, not be abandoned because the first was slow.
        Abandoning it would mean the decision "should this trade open" was
        answered by a stopwatch rather than by the gates.

        That is also why re-entry cannot be left to block: with no timeout, a
        task waiting on a lock it already holds waits forever. See the module
        docstring for the path that does it.
        """
        task = asyncio.current_task()
        if task is not None and self._owners.get(key) is task:
            # Already inside this key, on this task. Yield straight through and
            # touch nothing: the outer `async with` still owns the lock and is
            # the one that will release it.
            yield
            return

        lock = self._lock_for(key)
        if lock.locked():
            log.debug("locks.waiting", key=str(key))
        async with lock:
            if task is not None:
                self._owners[key] = task
            try:
                yield
            finally:
                # Before the lock is released, so `_owners` never names a task
                # for a key the next waiter has already taken.
                if task is not None:
                    self._owners.pop(key, None)


def trade_key(account_id: int, symbol: str) -> tuple[str, int, str]:
    """The key everything on the execution path serialises on.

    Account and symbol, not side: in hedge mode a long and a short on the same
    symbol are two positions, but they share one set of venue-side settings
    (leverage, margin mode) and one bracket conversation, and interleaving those
    two is not worth the concurrency it buys.
    """
    return ("trade", account_id, symbol)


__all__ = ["KeyedLocks", "trade_key"]
