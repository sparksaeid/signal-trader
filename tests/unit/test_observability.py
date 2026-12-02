"""Metrics, loop-lag alarming, and the scrubbing Sentry depends on.

The property worth testing here is not that a counter counts. It is that the
*silent* failures become visible: a loop that stopped turning, a task that keeps
dying, a credential on its way to a third party.
"""

from __future__ import annotations

import asyncio
import time

import pytest

from src.observability import metrics
from src.observability.loop import LoopLagMonitor
from src.observability.sentry import _before_send, _before_send_transaction
from src.security.scrub import register_secret


def sample(name: str, **labels: str) -> float:
    value = metrics.value_of(name, **labels)
    return 0.0 if value is None else value


class TestTheRegistry:
    def test_every_metric_is_on_our_own_registry(self) -> None:
        """Not the process-global one.

        The default registry is shared with anything else that imports
        prometheus_client, and it is what makes a second import in a test suite
        raise "Duplicated timeseries". Owning it means the scrape contains
        exactly what we declared.
        """
        names = {metric.name for metric in metrics.REGISTRY.collect()}
        assert "sst_event_loop_lag_seconds" in names
        assert "sst_positions_unprotected" in names

    def test_build_info_says_what_is_running(self) -> None:
        metrics.describe_build(version="9.9.9", environment="test")
        assert sample("sst_build_info", version="9.9.9", environment="test") == 1.0

    def test_labels_are_readable_without_touching_library_internals(self) -> None:
        metrics.SIGNALS_DENIED.labels(code="daily_loss_limit").inc()
        assert sample("sst_signals_denied_total", code="daily_loss_limit") >= 1.0


class TestLoopLag:
    """The monitor exists for one shape of failure: nothing raises, nothing
    crashes, and every safety coroutine simply stops getting a turn."""

    @pytest.mark.asyncio
    async def test_an_idle_loop_measures_almost_no_lag(self) -> None:
        monitor = LoopLagMonitor(interval=0.01)
        lag = await monitor.sample()
        # Generous: a shared CI box and a Windows timer with 15.6 ms resolution
        # both live under this. The assertion is "not stalled", not "fast".
        assert lag < 0.5

    @pytest.mark.asyncio
    async def test_work_that_never_yields_shows_up_as_lag(self) -> None:
        """The simulated failure the phase-8 exit criterion asks for.

        A busy loop rather than ``time.sleep`` on purpose, and the reason is the
        test suite itself: ``blockbuster`` is armed here and turns a sleeping
        call on the loop into a failure, which is the *static* half of this
        problem already solved. This is the half it cannot see -- code that
        blocks by simply not yielding. No syscall is made, no patched function
        is entered, nothing raises, and every safety coroutine waits anyway.

        In production that is a tight retry, a large Decimal reduction, or a
        template render over a big payload. Only measurement finds it.
        """
        monitor = LoopLagMonitor(interval=0.01)

        async def hog() -> None:
            await asyncio.sleep(0)
            until = time.perf_counter() + 0.3
            while time.perf_counter() < until:
                pass

        busy = asyncio.create_task(hog())
        lag = await monitor.sample()
        await busy

        assert lag > 0.1, "a third of a second of unyielding work must be measurable"
        assert monitor.peak >= lag

    @pytest.mark.asyncio
    async def test_the_owner_is_told_only_once_a_stall_persists(self) -> None:
        """A single spike is a log line; a sustained one is a message.

        Paging somebody for one slow startup tick teaches them to ignore the
        page, which is worse than not sending it.
        """
        alarms: list[tuple[float, int]] = []

        async def notify(lag: float, samples: int) -> None:
            alarms.append((lag, samples))

        monitor = LoopLagMonitor(interval=0.001, alarm_seconds=0.0, alarm_samples=3, notify=notify)

        await monitor.sample()
        assert alarms == [], "one sample over the line is not an alarm"
        await monitor.sample()
        assert alarms == []
        await monitor.sample()
        assert len(alarms) == 1, "the third consecutive sample is"

        # And it stays at one while the stall continues, rather than sending a
        # message per second for as long as the loop is unhappy.
        await monitor.sample()
        assert len(alarms) == 1

    @pytest.mark.asyncio
    async def test_recovery_rearms_the_alarm(self) -> None:
        alarms: list[tuple[float, int]] = []

        async def notify(lag: float, samples: int) -> None:
            alarms.append((lag, samples))

        monitor = LoopLagMonitor(interval=0.001, alarm_seconds=0.0, alarm_samples=1, notify=notify)
        await monitor.sample()
        assert len(alarms) == 1

        # A threshold nothing can exceed stands in for the loop recovering.
        monitor.alarm_seconds = 3600.0
        await monitor.sample()
        monitor.alarm_seconds = 0.0
        await monitor.sample()
        assert len(alarms) == 2, "a stall after a recovery is a new stall"

    @pytest.mark.asyncio
    async def test_a_failing_notifier_does_not_kill_the_monitor(self) -> None:
        """A monitor that dies because it could not report stops reporting
        everything else too."""

        async def broken(lag: float, samples: int) -> None:
            raise RuntimeError("outbox is down")

        monitor = LoopLagMonitor(interval=0.001, alarm_seconds=0.0, alarm_samples=1, notify=broken)
        await monitor.sample()  # must not raise
        assert monitor.peak >= 0.0


class TestSentryScrubbing:
    """Sentry is the one component that deliberately sends what it knows
    somewhere else, which makes a leak a transmission rather than a local file."""

    def test_a_registered_secret_is_masked_wherever_it_is_nested(self) -> None:
        register_secret("sk-live-abcdefghijklmnop")
        event = {
            "exception": {
                "values": [{"value": "bingx rejected key sk-live-abcdefghijklmnop for account 3"}]
            }
        }
        cleaned = _before_send(event, {})
        assert cleaned is not None
        rendered = repr(cleaned)
        assert "sk-live-abcdefghijklmnop" not in rendered
        assert "***" in rendered

    def test_anything_named_like_a_credential_is_masked_by_key(self) -> None:
        event = {"extra": {"api_key": "not-registered-anywhere", "symbol": "BTC/USDT:USDT"}}
        cleaned = _before_send(event, {})
        assert cleaned is not None
        assert cleaned["extra"]["api_key"] == "***"
        # And the scrub is targeted, not a blanket: diagnostics survive.
        assert cleaned["extra"]["symbol"] == "BTC/USDT:USDT"

    def test_health_check_transactions_are_dropped(self) -> None:
        assert _before_send_transaction({"transaction": "/health"}, {}) is None
        assert _before_send_transaction({"transaction": "/api/v1/health"}, {}) is None

    def test_a_real_transaction_survives_and_is_scrubbed(self) -> None:
        event = {"transaction": "/api/v1/trades", "extra": {"authorization": "Bearer abc"}}
        cleaned = _before_send_transaction(event, {})
        assert cleaned is not None
        assert cleaned["extra"]["authorization"] == "***"
