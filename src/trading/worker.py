"""The worker that turns parsed signals into positions, and the loops around it.

Three supervised tasks live here, and each is deliberately thin: all of the
judgement is in the executor, the reconciler and the closer, and these only
decide *when* to call them.

**The execution worker** takes the same shape as the parse worker, for the same
reason. A queue carries a signal from the parser within milliseconds; a poll
finds anything the queue could not, because a queue lives in memory and a
process that restarts between the parse and the trade would otherwise drop the
signal silently. The poll is the contract and the queue is the optimisation.

Unlike the parse worker there is no *claim* step, and that is not an oversight.
Claiming exists to stop two workers spending two model calls on one message;
here the second attempt costs a database read, because the executor asks
whether this signal already produced a trade on this account and the unique
constraint underneath makes the answer binding even across processes.

**The reconcile loop** runs the sweep on a timer after the blocking one at
startup has already agreed with every venue.

**The maintenance loop** expires entries that never filled. Slow on purpose:
nothing here is urgent, and a tick that costs a query every thirty seconds is a
tick nobody has to think about.

Every loop swallows its own exceptions and continues. A worker that dies is a
system that has silently stopped trading, which is worse than one that logs the
same error repeatedly -- and the supervisor above restarts anything that does
manage to escape.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import time

from src.config.logging import get_logger
from src.db.base import utcnow
from src.db.uow import UnitOfWorkFactory
from src.observability import metrics
from src.trading.closer import Closer
from src.trading.executor import Executor
from src.trading.reconciler import INTERVAL_SECONDS, Reconciler

log = get_logger(__name__)

#: How long to wait on the queue before falling back to a poll.
QUEUE_TIMEOUT_SECONDS = 2.0

#: How many unacted signals one poll takes. Small: each one is a decision that
#: takes a database lock and talks to a venue, and a large batch would hold the
#: newest signal behind the oldest.
POLL_BATCH = 10

#: How far back the poll looks. Past this the freshness gate refuses a signal
#: anyway -- and refusing it writes a row, which is what stops a stale signal
#: from being reconsidered for ever.
LOOKBACK_MINUTES = 15

#: How often entries past their deadline are swept up.
MAINTENANCE_SECONDS = 30.0


class ExecutionWorker:
    """Parsed signals in, positions out. Queue for latency, poll for durability."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        queue: asyncio.Queue[int],
        executor: Executor,
        *,
        queue_timeout: float = QUEUE_TIMEOUT_SECONDS,
        lookback_minutes: int = LOOKBACK_MINUTES,
    ) -> None:
        self._uow = uow_factory
        self._queue = queue
        self._executor = executor
        self._queue_timeout = queue_timeout
        self._lookback = lookback_minutes

    async def run(self) -> None:
        log.info("execution.worker_started", lookback_minutes=self._lookback)
        while True:
            await self.run_once()

    async def run_once(self) -> list[int]:
        """One pass: drain what is queued, or sweep for what is not.

        Separate from :meth:`run` for the same reason the reconciler's sweep and
        the watchdog's are: a loop that cannot be stepped can only be tested by
        cancelling it, and cancelling a task mid-transaction is a torn
        transaction rather than a test.

        Returns the signal ids it acted on.
        """
        signal_id: int | None = None
        with contextlib.suppress(TimeoutError):
            signal_id = await asyncio.wait_for(self._queue.get(), timeout=self._queue_timeout)

        if signal_id is not None:
            await self._safely(signal_id)
            return [signal_id]

        acted = await self._unacted()
        for pending in acted:
            await self._safely(pending)
        return acted

    async def _unacted(self) -> list[int]:
        since = utcnow() - dt.timedelta(minutes=self._lookback)
        async with self._uow.read_only() as uow:
            return [
                int(signal.id)
                for signal in await uow.signals.unacted(since=since, limit=POLL_BATCH)
            ]

    async def _safely(self, parsed_signal_id: int) -> None:
        """One signal. A failure here must never take the worker down.

        The next signal may be perfectly tradable, and a dead execution worker
        is a system that has stopped trading without saying so.
        """
        try:
            outcomes = await self._executor.execute_signal(parsed_signal_id)
        except Exception as exc:
            # **Written down, not only logged.** This caught, logged and
            # returned -- and `_unacted` then handed the same signal back every
            # two seconds for the next fifteen minutes, failing the same way
            # each time, while the owner's card said "not acted on yet". The
            # log line is for the operator; the reason has to reach the screen.
            log.exception("execution.failed", parsed_signal_id=parsed_signal_id)
            await self._record_failure(parsed_signal_id, exc)
            return
        for outcome in outcomes:
            log.info(
                "execution.outcome",
                parsed_signal_id=parsed_signal_id,
                account_id=outcome.account_id,
                trade_id=outcome.trade_id,
                status=outcome.status.value,
                deny_reason=outcome.denial.code.value if outcome.denial else None,
                detail=outcome.detail,
            )

    async def _record_failure(self, parsed_signal_id: int, exc: BaseException) -> None:
        """Put the reason on the signal, so the card stops saying nothing.

        Its own transaction and its own `suppress`: this runs because something
        already went wrong, and a failure to write the reason down must not
        replace the failure it is describing.
        """
        with contextlib.suppress(Exception):
            async with self._uow() as uow:
                signal = await uow.signals.get(parsed_signal_id)
                if signal is None or signal.route_denial_code == "execution_error":
                    # Already said. `_unacted` hands this signal back every two
                    # seconds for fifteen minutes, so writing the same sentence
                    # each time would be four hundred transactions per failing
                    # signal, on a box with one core.
                    return
                signal.route_denial_code = "execution_error"
                signal.route_denial_detail = f"{type(exc).__name__}: {exc}"[:2000]


class ReconcileLoop:
    """The periodic sweep. The blocking one at startup is the composition root's."""

    def __init__(self, reconciler: Reconciler, *, interval: float = INTERVAL_SECONDS) -> None:
        self._reconciler = reconciler
        self._interval = interval

    async def run(self) -> None:
        log.info("reconcile.loop_started", interval_seconds=self._interval)
        while True:
            await asyncio.sleep(self._interval)
            try:
                report = await self._reconciler.run_once()
            except Exception:  # pragma: no cover - run_once already catches per account
                metrics.RECONCILES.labels(outcome="error").inc()
                log.exception("reconcile.loop_failed")
                continue
            metrics.RECONCILES.labels(outcome="clean" if report.clean else "repaired").inc()
            # Stamped only on a sweep that finished. This is the heartbeat an
            # alert watches: a reconciler that stops looping raises nothing and
            # logs nothing, and everything downstream keeps sizing positions
            # against counts nobody has agreed with the venue since.
            metrics.LAST_RECONCILE.set(time.time())


class MaintenanceLoop:
    """Expiring entries that never filled.

    A crypto venue offers no good-till-date on a limit order, so unlike MT --
    where the broker enforces the lifetime and the bot's only job is to notice
    afterwards -- somebody has to sweep. What survives a restart is
    ``trade.expires_at``, not a timer, so a process that was down over the
    deadline still expires the order on its next tick.
    """

    def __init__(self, closer: Closer, *, interval: float = MAINTENANCE_SECONDS) -> None:
        self._closer = closer
        self._interval = interval

    async def run(self) -> None:
        log.info("maintenance.started", interval_seconds=self._interval)
        while True:
            await asyncio.sleep(self._interval)
            try:
                await self._closer.expire_stale()
            except Exception:
                log.exception("maintenance.failed")


__all__ = [
    "LOOKBACK_MINUTES",
    "MAINTENANCE_SECONDS",
    "POLL_BATCH",
    "QUEUE_TIMEOUT_SECONDS",
    "ExecutionWorker",
    "MaintenanceLoop",
    "ReconcileLoop",
]
