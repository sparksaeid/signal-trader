from __future__ import annotations

import asyncio

import pytest

from src.runtime.lifecycle import Lifecycle

pytestmark = pytest.mark.unit


async def test_drain_returns_immediately_when_idle() -> None:
    assert await Lifecycle().drain(deadline_seconds=0.1) is True


async def test_drain_waits_for_a_critical_section() -> None:
    lifecycle = Lifecycle()
    released = asyncio.Event()

    async def work() -> None:
        async with lifecycle.critical("place_order", trade_id=7):
            await released.wait()

    task = asyncio.create_task(work())
    await asyncio.sleep(0)
    assert lifecycle.pending_critical == [{"name": "place_order", "trade_id": 7}]

    assert await lifecycle.drain(deadline_seconds=0.05) is False

    released.set()
    await task
    assert await lifecycle.drain(deadline_seconds=0.5) is True


async def test_shielded_work_survives_cancellation() -> None:
    """An in-flight order must complete even if its caller is cancelled."""
    lifecycle = Lifecycle()
    completed = False

    async def place_order() -> str:
        nonlocal completed
        await asyncio.sleep(0.05)
        completed = True
        return "ok"

    task = asyncio.create_task(lifecycle.shield(place_order(), name="place_order"))
    await asyncio.sleep(0.01)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.1)
    assert completed is True


async def test_shutdown_is_idempotent() -> None:
    lifecycle = Lifecycle()
    assert lifecycle.shutting_down is False
    lifecycle.request_shutdown("SIGTERM")
    lifecycle.request_shutdown("SIGTERM")
    assert lifecycle.shutting_down is True
