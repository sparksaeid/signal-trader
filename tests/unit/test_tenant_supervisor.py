"""The supervisor can start a listener that connected after tenant startup."""

from __future__ import annotations

import asyncio

import pytest

from src.runtime.tenants import TenantSupervisor

pytestmark = pytest.mark.asyncio


class FakeRuntime:
    def __init__(self, ready: bool) -> None:
        self.ready = ready
        self.calls = 0

    async def refresh_listener(self) -> bool:
        self.calls += 1
        return self.ready


def _supervisor() -> TenantSupervisor:
    return TenantSupervisor(
        settings=None,  # type: ignore[arg-type]
        root_factory=None,  # type: ignore[arg-type]
        hub=None,  # type: ignore[arg-type]
        marks=None,  # type: ignore[arg-type]
        renderer=None,  # type: ignore[arg-type]
        bot=None,
    )


async def test_a_connected_session_starts_the_existing_runtime_listener() -> None:
    supervisor = _supervisor()
    runtime = FakeRuntime(ready=True)
    supervisor._runtimes[7] = runtime  # type: ignore[assignment]

    assert await supervisor.refresh_listener(7) is True
    assert runtime.calls == 1


async def test_an_unknown_owner_wakes_the_admission_loop() -> None:
    supervisor = _supervisor()

    assert await supervisor.refresh_listener(99) is False
    assert supervisor._wake.is_set()
    assert await asyncio.wait_for(supervisor._wake.wait(), timeout=0.1)
