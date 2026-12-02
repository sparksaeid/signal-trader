"""Is the event loop still turning.

Every safety property in this system is a coroutine that has to get a turn. The
protection watchdog re-places a missing stop, the reconciler agrees with the
venue, the outbox tells the owner what happened -- and all of them are asleep
until the loop schedules them. One blocking call on the loop stops all of it at
once, silently: no exception is raised, no task crashes, and the supervisor sees
nothing to restart. The process looks alive and does nothing.

So this measures the one number that catches every version of it. Ask for a
sleep of exactly *n* seconds, and see how much later than *n* you actually wake
up. The overshoot is time the loop spent somewhere it could not be interrupted.

**What counts as bad here.** Ordinary scheduling noise is single-digit
milliseconds. A slow query or a large template render shows up in the tens.
Anything past a second means something synchronous is running on the loop -- a
file read, a ``requests`` call, a ``time.sleep``, a CPU-bound loop -- and an
order placed in that window is an order nobody is watching.

**Windows deserves its own threshold, and gets one by being generous.** The
default timer resolution there is about 15.6 ms, so a sleep routinely returns
late by that much for reasons that are not this program's fault. The warning
threshold is far above it, which keeps the alarm about blocking calls rather
than about which operating system the box runs. The client VPS is Windows, so
this is not hypothetical.

**Two levels, deliberately.** A warning is a log line, because a one-off spike
during startup is normal and paging somebody for it teaches them to ignore the
page. The notification needs the stall to *persist* across consecutive samples,
because that is the shape of a loop that is actually wedged rather than busy.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from src.config.logging import get_logger
from src.observability import metrics

log = get_logger(__name__)

#: How often to take a sample. One per second is free, and fine-grained enough
#: that a stall is caught while it is still happening rather than afterwards.
DEFAULT_INTERVAL = 1.0
#: A log line. Ten times the worst ordinary Windows timer noise.
DEFAULT_WARN_SECONDS = 0.25
#: A notification, once it has persisted. At this point a coroutine that was
#: due to move a stop has been waiting a whole second.
DEFAULT_ALARM_SECONDS = 1.0
#: Consecutive samples over the alarm threshold before the owner is told.
DEFAULT_ALARM_SAMPLES = 3


class LoopLagMonitor:
    """A supervised task that watches the loop it is running on.

    ``notify`` is an optional coroutine taking ``(lag, samples)``; the
    application wires it to the outbox. Left unset the monitor still records and
    still logs, which is what the corpus harness and the tests want.
    """

    def __init__(
        self,
        *,
        interval: float = DEFAULT_INTERVAL,
        warn_seconds: float = DEFAULT_WARN_SECONDS,
        alarm_seconds: float = DEFAULT_ALARM_SECONDS,
        alarm_samples: int = DEFAULT_ALARM_SAMPLES,
        notify: Any = None,
    ) -> None:
        self.interval = interval
        self.warn_seconds = warn_seconds
        self.alarm_seconds = alarm_seconds
        self.alarm_samples = alarm_samples
        self._notify = notify
        self.peak = 0.0
        self._over = 0
        #: True while an alarm is outstanding, so the owner is told once per
        #: stall rather than once per sample for as long as it lasts.
        self._alarmed = False

    async def sample(self) -> float:
        """One measurement. Returns the lag in seconds."""
        started = time.perf_counter()
        await asyncio.sleep(self.interval)
        lag = max(0.0, time.perf_counter() - started - self.interval)

        metrics.LOOP_LAG.observe(lag)
        if lag > self.peak:
            self.peak = lag
            metrics.LOOP_LAG_PEAK.set(lag)

        if lag >= self.alarm_seconds:
            self._over += 1
        else:
            if self._alarmed:
                log.info("loop.recovered", peak_seconds=round(self.peak, 3))
            self._over = 0
            self._alarmed = False

        if lag >= self.warn_seconds:
            log.warning(
                "loop.lagging",
                lag_seconds=round(lag, 3),
                consecutive_over_alarm=self._over,
            )

        if self._over >= self.alarm_samples and not self._alarmed:
            self._alarmed = True
            log.error("loop.stalled", lag_seconds=round(lag, 3), samples=self._over)
            if self._notify is not None:
                try:
                    await self._notify(lag, self._over)
                except Exception:
                    # A monitor that dies because it could not report is a
                    # monitor that stops reporting everything else too.
                    log.exception("loop.alarm_notify_failed")

        return lag

    async def run(self) -> None:
        """Loop until cancelled. Registered as a non-critical supervised task."""
        log.info(
            "loop.monitor_started",
            interval=self.interval,
            warn_seconds=self.warn_seconds,
            alarm_seconds=self.alarm_seconds,
        )
        while True:
            await self.sample()


__all__ = [
    "DEFAULT_ALARM_SAMPLES",
    "DEFAULT_ALARM_SECONDS",
    "DEFAULT_INTERVAL",
    "DEFAULT_WARN_SECONDS",
    "LoopLagMonitor",
]
