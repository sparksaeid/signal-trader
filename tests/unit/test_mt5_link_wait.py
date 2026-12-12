"""The add-account wait must stop when the bridge has already answered."""

from __future__ import annotations

import time

import pytest

from src.api.routers.accounts import _wait_for_link
from src.domain.enums import Mt5LinkStatus

pytestmark = pytest.mark.unit


class _Link:
    def __init__(self, status: Mt5LinkStatus, error: str | None = None) -> None:
        self.status = status
        self.last_error = error


async def test_a_degraded_link_stops_the_wait_with_its_reason() -> None:
    replies = iter(
        [
            _Link(Mt5LinkStatus.PENDING),
            _Link(Mt5LinkStatus.DEGRADED, "host_capacity_reached"),
        ]
    )
    calls: list[int] = []

    async def probe() -> _Link:
        calls.append(1)
        return next(replies)

    async def no_sleep(_seconds: float) -> None:
        return None

    status, error = await _wait_for_link(probe, deadline=time.monotonic() + 30.0, sleep=no_sleep)

    assert status is Mt5LinkStatus.DEGRADED
    assert error == "host_capacity_reached"
    assert len(calls) == 2


async def test_connected_ends_the_wait_immediately() -> None:
    async def probe() -> _Link:
        return _Link(Mt5LinkStatus.CONNECTED)

    async def no_sleep(_seconds: float) -> None:
        raise AssertionError("a connected link must not sleep")

    status, error = await _wait_for_link(probe, deadline=time.monotonic() + 30.0, sleep=no_sleep)

    assert status is Mt5LinkStatus.CONNECTED
    assert error is None
