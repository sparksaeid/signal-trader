"""Supervised long-running tasks.

Every background worker runs under a supervisor that restarts it with
exponential backoff.  A task marked ``critical`` that keeps dying is treated as
a systemic failure: the supervisor escalates via ``on_critical_failure``, which
the application wires to the kill switch.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from src.config.logging import get_logger
from src.observability import metrics

log = get_logger(__name__)

TaskFactory = Callable[[], Awaitable[None]]


class FailureHandler(Protocol):
    async def __call__(self, task_name: str, error: BaseException) -> None: ...


@dataclass
class SupervisedTask:
    name: str
    factory: TaskFactory
    critical: bool = False
    max_consecutive_failures: int = 5
    backoff_initial: float = 1.0
    backoff_max: float = 60.0
    failures: int = field(default=0, init=False)
    restarts: int = field(default=0, init=False)


class Supervisor:
    def __init__(self, on_critical_failure: FailureHandler | None = None) -> None:
        self._tasks: list[SupervisedTask] = []
        self._on_critical_failure = on_critical_failure

    def add(self, name: str, factory: TaskFactory, *, critical: bool = False) -> None:
        self._tasks.append(SupervisedTask(name=name, factory=factory, critical=critical))

    @property
    def names(self) -> list[str]:
        return [t.name for t in self._tasks]

    async def run(self, shutdown: asyncio.Event) -> None:
        """Run every registered task until shutdown is requested."""
        async with asyncio.TaskGroup() as tg:
            runners = [
                tg.create_task(self._run_one(task, shutdown), name=f"sst:{task.name}")
                for task in self._tasks
            ]
            tg.create_task(self._stop_on_shutdown(shutdown, runners), name="sst:shutdown-latch")

    async def _stop_on_shutdown(
        self, shutdown: asyncio.Event, runners: list[asyncio.Task[None]]
    ) -> None:
        """Cancel every supervised task once shutdown is asked for.

        Setting the event is not enough, and an earlier version of this file
        believed it was. Most of what runs here is a library loop that never
        returns and has never heard of our event -- aiogram's polling, the
        uvicorn server, each exchange stream listener. A supervisor that only
        raised a flag left the task group waiting on them forever: SIGINT
        arrived, the flag went up, and the process kept running. Everything
        downstream of shutdown therefore never happened either -- no draining of
        critical sections, no flushing of the outbox, no closing of sessions.

        Cancelling is safe precisely because of that drain. An in-flight
        ``createOrder`` runs inside ``Lifecycle.shield``, which is immune to
        this cancellation, and ``Application.shutdown`` waits for it afterwards.
        """
        await shutdown.wait()
        log.info("supervisor.stopping", tasks=len(runners))
        for runner in runners:
            runner.cancel()

    async def _run_one(self, task: SupervisedTask, shutdown: asyncio.Event) -> None:
        backoff = task.backoff_initial
        # Declared before the first run so the series exists at zero rather than
        # appearing only once something has gone wrong. A gauge that is absent
        # and a gauge that is down look the same to an alert rule.
        up = metrics.TASK_UP.labels(task=task.name)
        up.set(0)
        while not shutdown.is_set():
            try:
                log.info("task.start", task=task.name, restarts=task.restarts)
                up.set(1)
                await task.factory()
                up.set(0)
                log.info("task.finished", task=task.name)
                return
            except asyncio.CancelledError:
                up.set(0)
                log.info("task.cancelled", task=task.name)
                raise
            except Exception as exc:
                up.set(0)
                task.failures += 1
                task.restarts += 1
                metrics.TASK_RESTARTS.labels(
                    task=task.name, critical=str(task.critical).lower()
                ).inc()
                log.exception(
                    "task.crashed",
                    task=task.name,
                    consecutive_failures=task.failures,
                    critical=task.critical,
                )
                if task.critical and task.failures >= task.max_consecutive_failures:
                    log.error("task.critical_failure", task=task.name)
                    if self._on_critical_failure is not None:
                        await self._on_critical_failure(task.name, exc)
                    return
                # Jitter, so several dependent tasks do not retry in lockstep.
                delay = min(backoff, task.backoff_max) * (0.5 + random.random())  # noqa: S311
                try:
                    await asyncio.wait_for(shutdown.wait(), timeout=delay)
                    return  # shutdown arrived while backing off
                except TimeoutError:
                    pass
                backoff = min(backoff * 2, task.backoff_max)
