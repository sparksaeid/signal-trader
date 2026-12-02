from __future__ import annotations

import asyncio

import pytest

from src.runtime.supervisor import Supervisor

pytestmark = pytest.mark.unit


async def test_crashed_task_is_restarted() -> None:
    attempts = 0
    shutdown = asyncio.Event()

    async def flaky() -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RuntimeError("boom")
        shutdown.set()
        await shutdown.wait()

    sup = Supervisor()
    sup.add("flaky", flaky)
    async with asyncio.timeout(10):
        await sup.run(shutdown)
    assert attempts == 3


async def test_repeatedly_failing_critical_task_escalates() -> None:
    escalated: list[str] = []
    shutdown = asyncio.Event()

    async def on_failure(task_name: str, error: BaseException) -> None:
        escalated.append(task_name)
        shutdown.set()

    async def always_fails() -> None:
        raise RuntimeError("nope")

    sup = Supervisor(on_critical_failure=on_failure)
    sup.add("executor", always_fails, critical=True)
    sup._tasks[0].backoff_initial = 0.001
    sup._tasks[0].backoff_max = 0.001

    async with asyncio.timeout(10):
        await sup.run(shutdown)
    assert escalated == ["executor"]


async def test_a_task_that_never_watches_the_event_is_still_stopped() -> None:
    """Setting the shutdown event is not enough on its own.

    Found by pressing Ctrl+C and watching nothing happen. Most supervised tasks
    here -- aiogram's polling, the uvicorn server, the exchange stream
    listeners -- are library loops that never return and have never heard of our
    event. If the supervisor only sets a flag, its TaskGroup waits for them
    forever, the shutdown sequence never runs, and the drain that protects an
    in-flight createOrder never happens.
    """
    started = asyncio.Event()
    shutdown = asyncio.Event()

    async def never_returns() -> None:
        started.set()
        await asyncio.Event().wait()

    async def ask_it_to_stop() -> None:
        await started.wait()
        shutdown.set()

    sup = Supervisor()
    sup.add("polling", never_returns)

    async with asyncio.timeout(5):
        await asyncio.gather(sup.run(shutdown), ask_it_to_stop())


async def test_stopping_one_task_stops_them_all() -> None:
    """Shutdown is a property of the process, not of whichever task noticed."""
    running = {"a": False, "b": False}
    shutdown = asyncio.Event()
    both_started = asyncio.Event()

    async def worker(name: str) -> None:
        running[name] = True
        if all(running.values()):
            both_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            running[name] = False

    sup = Supervisor()
    sup.add("a", lambda: worker("a"))
    sup.add("b", lambda: worker("b"))

    async def ask_it_to_stop() -> None:
        await both_started.wait()
        shutdown.set()

    async with asyncio.timeout(5):
        await asyncio.gather(sup.run(shutdown), ask_it_to_stop())

    assert running == {"a": False, "b": False}
