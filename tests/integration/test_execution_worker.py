"""The worker between the parser and the executor.

Queue for latency, poll for durability -- the same shape as the parse worker,
and for the same reason. What is tested here is that the poll really is the
contract: a signal that never reached the queue, because the process restarted
between the parse and the trade, must still be traded.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from decimal import Decimal

import pytest

from src.db.base import utcnow
from src.domain.enums import SignalType, TradeStatus
from src.trading.executor import Executor
from src.trading.worker import ExecutionWorker
from tests.support.world import World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
def queue() -> asyncio.Queue[int]:
    return asyncio.Queue(maxsize=100)


@pytest.fixture
def worker(uow_factory, queue, executor: Executor) -> ExecutionWorker:
    # Short timeout so a test that wants the poll path does not wait two seconds
    # for it; the behaviour under test is which path finds the signal, not how
    # long the queue is given first.
    return ExecutionWorker(uow_factory, queue, executor, queue_timeout=0.01)


async def drain(worker: ExecutionWorker, *, passes: int = 3) -> None:
    """Step the worker, rather than racing a cancel against its transactions.

    ``run()`` is a two-line loop around ``run_once()``; stepping it is what the
    loop does, without a cancellation landing inside a unit of work and leaving
    the shared test connection in a torn savepoint.
    """
    for _ in range(passes):
        await worker.run_once()


class TestQueue:
    async def test_a_queued_signal_is_traded(
        self, world: World, worker: ExecutionWorker, queue, uow_factory
    ) -> None:
        signal = await world.signal()
        queue.put_nowait(signal.id)

        await drain(worker)

        async with uow_factory.read_only() as uow:
            statuses = [trade.status for trade in await uow.trades.list_all()]
        assert len(statuses) == 1
        assert statuses[0] in (TradeStatus.OPEN, TradeStatus.OPENING)


class TestPoll:
    async def test_a_signal_that_never_reached_the_queue_is_still_traded(
        self, world: World, worker: ExecutionWorker, uow_factory
    ) -> None:
        """The restart case, and the reason the poll rather than the queue is the
        contract. A queue lives in memory; a process that dies between the parse
        and the trade would otherwise drop the signal without saying so."""
        await world.signal()

        await drain(worker)

        async with uow_factory.read_only() as uow:
            assert await uow.trades.count() == 1

    async def test_a_signal_already_acted_on_is_not_acted_on_again(
        self, world: World, worker: ExecutionWorker, executor: Executor, uow_factory
    ) -> None:
        """The poll asks for signals with no trade, and the executor asks again
        under the lock. The unique constraint is what makes the answer binding
        across processes."""
        signal = await world.signal()
        first = (await executor.open_trade(signal.id, world.route))[0]
        assert first.opened

        await drain(worker)

        async with uow_factory.read_only() as uow:
            assert await uow.trades.count() == 1

    async def test_a_management_message_is_never_picked_up(
        self, world: World, worker: ExecutionWorker, uow_factory
    ) -> None:
        """The client's instruction reaches even the poll: the query asks only
        for signals that open a position."""
        signal = await world.signal()
        signal.signal_type = SignalType.CLOSE
        await world.session.flush()

        await drain(worker)

        async with uow_factory.read_only() as uow:
            assert await uow.trades.count() == 0

    async def test_the_poll_does_not_reach_back_indefinitely(
        self, world: World, uow_factory, executor: Executor, queue
    ) -> None:
        """A signal nothing routed never produces a row, so without a window it
        would be retried on every poll for ever. Past the window the freshness
        gate refuses it anyway -- and refusing it *writes* a row, which is how a
        merely stale signal settles after one attempt."""
        signal = await world.signal()
        signal.created_at = utcnow() - dt.timedelta(days=2)
        await world.session.flush()

        worker = ExecutionWorker(
            uow_factory, queue, executor, queue_timeout=0.01, lookback_minutes=15
        )
        await drain(worker)

        async with uow_factory.read_only() as uow:
            assert await uow.trades.count() == 0


class TestResilience:
    async def test_one_bad_signal_does_not_stop_the_worker(
        self, world: World, worker: ExecutionWorker, queue, uow_factory
    ) -> None:
        """A dead execution worker is a system that has stopped trading without
        saying so, which is worse than one that logs the same error twice."""
        queue.put_nowait(999_999)  # no such signal
        good = await world.signal()
        queue.put_nowait(good.id)

        await drain(worker)

        async with uow_factory.read_only() as uow:
            acted_on = [trade.parsed_signal_id for trade in await uow.trades.list_all()]
        assert acted_on == [good.id]

    async def test_a_denied_signal_leaves_a_row_and_the_worker_carries_on(
        self, world: World, worker: ExecutionWorker, queue, uow_factory
    ) -> None:
        world.profile.block_symbols = ["BTC/USDT:USDT"]
        await world.session.flush()

        first = await world.signal()
        queue.put_nowait(first.id)
        await drain(worker)

        async with uow_factory.read_only() as uow:
            rows = [(trade.status, trade.deny_reason) for trade in await uow.trades.list_all()]
        assert rows == [(TradeStatus.DENIED, "symbol_blocked")]


class TestHandoff:
    async def test_the_parse_worker_hands_a_completed_parse_to_the_queue(self, uow_factory) -> None:
        """The optimisation half. A full queue drops the newest id rather than
        raising, because the executor's poll is what guarantees delivery."""
        from src.parsing.worker import ParseWorker

        outbound: asyncio.Queue[int] = asyncio.Queue(maxsize=1)
        worker = ParseWorker(uow_factory, asyncio.Queue(), outbound=outbound)

        worker._hand_off(1)
        worker._hand_off(2)  # the queue is full; this is dropped, not raised

        assert outbound.get_nowait() == 1
        assert outbound.empty()

    async def test_a_parse_worker_with_no_outbound_queue_still_parses(self, uow_factory) -> None:
        """The corpus harness and the parser report want exactly this: parsing
        that trades nothing."""
        from src.parsing.worker import ParseWorker

        worker = ParseWorker(uow_factory, asyncio.Queue())
        worker._hand_off(1)  # must not raise


class TestPercent:
    async def test_the_worker_is_the_only_thing_between_a_parse_and_a_position(
        self, world: World, worker: ExecutionWorker, queue, uow_factory
    ) -> None:
        """End to end through the worker: a parsed signal becomes a protected
        position with its planned numbers written down."""
        signal = await world.signal()
        queue.put_nowait(signal.id)

        await drain(worker)

        async with uow_factory.read_only() as uow:
            trades = list(await uow.trades.list_all())
            assert len(trades) == 1
            trade = trades[0]
            qty, risk, stop, confirmed = (
                trade.planned_qty,
                trade.planned_risk_usd,
                trade.sl_price,
                trade.sl_confirmed,
            )
        assert qty is not None and qty > Decimal(0)
        assert risk is not None and risk > Decimal(0)
        assert stop == Decimal(70_000)
        assert confirmed is True
