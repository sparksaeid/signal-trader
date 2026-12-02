"""The dead man's switch: a missed ping outside the box is the alert.

The ping is deliberately unremarkable to run and unremarkable to fail -- it
must never make the *process* unhealthy, because a bot that trades while its
monitor is having a bad day is still the bot the positions need. What these
tests hold to is the contract: fire the GET when enabled and due, fire nothing
when disabled, and swallow every failure the network can produce.
"""

from __future__ import annotations

from typing import Any

import pytest

from src.config.settings import Settings
from src.db.uow import UnitOfWorkFactory
from src.runtime.scheduler import PING_EVERY, Scheduler

pytestmark = pytest.mark.unit


class StubClient:
    """The part of the client ``ping_monitor`` uses, and nothing more."""

    def __init__(self, status: int = 200, fail: Exception | None = None) -> None:
        self.status = status
        self.fail = fail
        self.calls: list[str] = []

    async def __aenter__(self) -> StubClient:
        return self

    async def __aexit__(self, *exc: Any) -> bool:
        return False

    async def get(self, url: str) -> Any:
        self.calls.append(url)
        if self.fail is not None:
            raise self.fail
        return SimpleResponse(self.status)


class SimpleResponse:
    def __init__(self, status: int) -> None:
        self.status_code = status


def make_scheduler(settings: Settings) -> Scheduler:
    """A scheduler that will never touch a database: only the ping runs."""
    return Scheduler(uow_factory=UnitOfWorkFactory.__new__(UnitOfWorkFactory), settings=settings)


def monitor_settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None,
        monitoring={
            "enabled": False,
            "ping_url": "",
            **overrides,
        },
    )


async def test_disabled_pings_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("an unset monitor must not open a client")

    monkeypatch.setattr("src.runtime.scheduler.make_async_client", boom)
    await make_scheduler(monitor_settings()).ping_monitor()


async def test_due_ping_gets_the_url(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = StubClient()

    def client(settings_obj: Any, service: Any, **kwargs: Any) -> StubClient:
        assert settings_obj.monitoring.enabled is True
        assert service == "monitoring"
        assert kwargs["timeout"] == 5.0
        return stub

    monkeypatch.setattr("src.runtime.scheduler.make_async_client", client)
    scheduler = make_scheduler(monitor_settings(enabled=True, ping_url="https://hc-ping/sst"))
    await scheduler.ping_monitor()
    assert stub.calls == ["https://hc-ping/sst"]
    # It is now recently pinged: the clock starts over, not the process.
    assert scheduler._since_ping == 0.0


async def test_not_due_ping_goes_nowhere(monkeypatch: pytest.MonkeyPatch) -> None:
    stub = StubClient()
    monkeypatch.setattr("src.runtime.scheduler.make_async_client", lambda *a, **k: stub)
    scheduler = make_scheduler(monitor_settings(enabled=True, ping_url="https://hc-ping/sst"))
    scheduler._since_ping = PING_EVERY - 1
    await scheduler.ping_monitor()
    assert stub.calls == []
    assert scheduler._since_ping == PING_EVERY - 1


async def test_settings_url_but_not_enabled_pings_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def boom(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("url without the switch must not open a client")

    monkeypatch.setattr("src.runtime.scheduler.make_async_client", boom)
    await make_scheduler(
        monitor_settings(enabled=False, ping_url="https://hc-ping/sst")
    ).ping_monitor()


async def test_network_failure_is_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    def client(*args: Any, **kwargs: Any) -> StubClient:
        return StubClient(fail=ConnectionError("box is dark"))

    monkeypatch.setattr("src.runtime.scheduler.make_async_client", client)
    scheduler = make_scheduler(monitor_settings(enabled=True, ping_url="https://hc-ping/sst"))
    await scheduler.ping_monitor()  # must not raise
    # But the failure consumed the attempt, not the schedule: the next interval
    # tries again, because a monitor that cannot be reached is not a monitor
    # that must never be asked.
    assert scheduler._since_ping == 0.0


async def test_http_failure_is_reported_not_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "src.runtime.scheduler.make_async_client", lambda *a, **k: StubClient(status=500)
    )
    scheduler = make_scheduler(monitor_settings(enabled=True, ping_url="https://hc-ping/sst"))
    await scheduler.ping_monitor()  # a rejecting monitor is a log line, not a crash
