"""Per-key locks on the execution path.

The database constraints are the real guarantee and they are tested elsewhere.
What is checked here is the cheaper layer above them: that two coroutines
working on the same (account, symbol) genuinely take turns, and that two working
on different ones genuinely do not wait for each other.
"""

from __future__ import annotations

import asyncio

import pytest

from src.runtime.locks import KeyedLocks, trade_key

pytestmark = pytest.mark.unit


async def test_the_same_key_serialises() -> None:
    """The case the lock exists for.

    Two coroutines racing to place the take-profit ladder for one trade would
    both read "no legs yet" and both place one. No constraint catches that,
    because both ladders are legitimate rows.
    """
    locks = KeyedLocks()
    order: list[str] = []

    async def work(name: str, hold: float) -> None:
        async with locks.hold(trade_key(1, "BTC/USDT:USDT")):
            order.append(f"{name}:in")
            await asyncio.sleep(hold)
            order.append(f"{name}:out")

    await asyncio.gather(work("a", 0.02), work("b", 0))
    assert order in (
        ["a:in", "a:out", "b:in", "b:out"],
        ["b:in", "b:out", "a:in", "a:out"],
    )


async def test_different_keys_do_not_wait_for_each_other() -> None:
    locks = KeyedLocks()
    inside: list[str] = []
    both_in = asyncio.Event()

    async def work(symbol: str) -> None:
        async with locks.hold(trade_key(1, symbol)):
            inside.append(symbol)
            if len(inside) == 2:
                both_in.set()
            await asyncio.wait_for(both_in.wait(), timeout=1)

    await asyncio.gather(work("BTC/USDT:USDT"), work("ETH/USDT:USDT"))
    assert sorted(inside) == ["BTC/USDT:USDT", "ETH/USDT:USDT"]


async def test_the_same_symbol_on_two_accounts_is_two_keys() -> None:
    """Two accounts hold two independent positions. Serialising them together
    would make a slow venue on one account stall the other."""
    assert trade_key(1, "BTC/USDT:USDT") != trade_key(2, "BTC/USDT:USDT")


async def test_a_lock_is_released_when_the_body_raises() -> None:
    """A held lock after an exception would deadlock every later signal for that
    symbol -- silently, and only for that one market."""
    locks = KeyedLocks()
    key = trade_key(1, "BTC/USDT:USDT")

    with pytest.raises(RuntimeError):
        async with locks.hold(key):
            raise RuntimeError("boom")

    assert not locks.is_held(key)
    async with locks.hold(key):
        assert locks.is_held(key)


async def test_one_lock_per_key_is_created_once() -> None:
    locks = KeyedLocks()
    for _ in range(5):
        async with locks.hold(trade_key(1, "BTC/USDT:USDT")):
            pass
    assert len(locks) == 1


class TestTheSharedTableSurvivesInjection:
    """`application.py` builds one lock table and hands it to three components.

    All three then dropped it. `self._locks = locks or KeyedLocks()` looks
    unremarkable, but `KeyedLocks` defines `__len__`, so a table holding no keys
    -- which is every table at the moment it is injected -- is falsy, and each
    component quietly built its own instead. Nothing failed and nothing logged;
    the cross-component locking layer just was not there.
    """

    def test_an_empty_table_is_truthy(self) -> None:
        assert KeyedLocks(), "an empty lock table must not be falsy"

    def test_the_or_idiom_would_have_kept_it(self) -> None:
        # The exact expression the three constructors used.
        shared = KeyedLocks()
        assert (shared or KeyedLocks()) is shared

    @pytest.mark.parametrize(
        "build",
        [
            pytest.param(
                lambda locks: __import__("src.trading.executor", fromlist=["Executor"]).Executor(
                    None, None, locks=locks
                ),
                id="executor",
            ),
            pytest.param(
                lambda locks: __import__(
                    "src.trading.bracket", fromlist=["BracketManager"]
                ).BracketManager(None, None, locks=locks),
                id="brackets",
            ),
            pytest.param(
                lambda locks: __import__("src.trading.closer", fromlist=["Closer"]).Closer(
                    None, None, None, locks=locks
                ),
                id="closer",
            ),
        ],
    )
    def test_each_component_keeps_the_table_it_was_given(self, build) -> None:
        """The one that matters: serialising the execution path only works if
        every component locks against the *same* table."""
        shared = KeyedLocks()
        assert build(shared)._locks is shared


class TestReentry:
    """A task must not be able to wait on a lock it already holds.

    `Closer.close` holds `trade_key` and, still inside it, resizes the
    protection through `BracketManager.sync`, which takes the same key.
    `application.py` gives both components *one* `KeyedLocks`, so before this
    the close never returned -- and since `hold` has no timeout the lock was
    never released either, wedging every later operation on that market until
    the process was restarted.

    **Every wait in here is bounded**, because the failure being tested for is a
    hang. Run these against the unfixed lock and an unbounded `await` does not
    fail the suite, it stops it: pytest sits on the deadlock until something
    kills the process, which in CI is a job that never returns rather than a red
    one. The timeouts are what turn "this regressed" into a test failure.
    """

    async def test_a_task_can_re_enter_a_key_it_holds(self) -> None:
        locks = KeyedLocks()
        key = trade_key(3, "BTC/USDT:USDT")

        async def close() -> str:
            async with locks.hold(key):  # Closer.close
                return await sync()

        async def sync() -> str:
            async with locks.hold(key):  # BracketManager.sync, same key
                return "converged"

        # The timeout is the test: without re-entry this never returns.
        assert await asyncio.wait_for(close(), timeout=2) == "converged"

    async def test_the_lock_is_still_held_against_other_tasks_while_re_entered(
        self,
    ) -> None:
        """The half that must not regress.

        Re-entry is scoped to the owning task. If it leaked -- keyed on the key
        alone rather than on who holds it -- two signals for one symbol would
        run concurrently, which is the entire thing this lock prevents.
        """
        locks = KeyedLocks()
        key = trade_key(3, "BTC/USDT:USDT")
        inner_reached = asyncio.Event()
        other_got_in = False

        async def holder() -> None:
            async with locks.hold(key):  # noqa: SIM117 - the nesting is the subject: it models one call inside another
                async with locks.hold(key):  # re-entered
                    inner_reached.set()
                    await asyncio.sleep(0.05)

        async def other() -> None:
            nonlocal other_got_in
            await inner_reached.wait()
            async with locks.hold(key):
                other_got_in = True

        first = asyncio.create_task(holder())
        second = asyncio.create_task(other())
        try:
            await asyncio.wait_for(inner_reached.wait(), timeout=2)
            # A different task, while the owner sits inside its own re-entry.
            assert not other_got_in, "a second task must not enter a held key"
            await asyncio.wait_for(asyncio.gather(first, second), timeout=2)
        finally:
            for task in (first, second):
                task.cancel()
        assert other_got_in, "and it must get in once the owner leaves"

    async def test_the_key_is_released_after_the_outer_block(self) -> None:
        """Re-entry must not leave the key owned once the outer block ends,
        which would hand the next task a lock nobody releases."""
        locks = KeyedLocks()
        key = trade_key(3, "BTC/USDT:USDT")

        async def nested() -> None:
            async with locks.hold(key):  # noqa: SIM117 - the nesting is the subject: it models one call inside another
                async with locks.hold(key):
                    pass

        await asyncio.wait_for(nested(), timeout=2)
        assert not locks.is_held(key)

        # And the next taker gets in.
        await asyncio.wait_for(_take(locks, key), timeout=2)

    async def test_re_entry_unwinds_when_the_inner_block_raises(self) -> None:
        locks = KeyedLocks()
        key = trade_key(3, "BTC/USDT:USDT")

        async def nested() -> None:
            async with locks.hold(key):  # noqa: SIM117 - the nesting is the subject: it models one call inside another
                async with locks.hold(key):
                    raise RuntimeError("boom")

        with pytest.raises(RuntimeError):
            await asyncio.wait_for(nested(), timeout=2)

        assert not locks.is_held(key)
        await asyncio.wait_for(_take(locks, key), timeout=2)


async def _take(locks: KeyedLocks, key: object) -> None:
    async with locks.hold(key):
        pass
