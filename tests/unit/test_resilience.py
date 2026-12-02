"""Retry, rate limiting and circuit breaking.

The most important test in this file is the shortest one: a write is attempted
exactly once. Everything else here is about not hammering a struggling venue;
that one is about not opening a second position by accident.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from src.domain.enums import BreakerState
from src.exchanges.errors import (
    AmbiguousResultError,
    ExchangeUnavailableError,
    InsufficientFundsError,
    InvalidOrderError,
    RateLimitedError,
    TransientExchangeError,
)
from src.exchanges.resilience import (
    BreakerPolicy,
    CircuitBreaker,
    EndpointClass,
    RateLimits,
    Resilience,
    RetryPolicy,
)

pytestmark = pytest.mark.unit


class FakeClock:
    """A clock the test moves by hand, so a 30-second recovery costs nothing."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def make_resilience(
    clock: FakeClock | None = None, **kwargs: Any
) -> tuple[Resilience, list[float]]:
    """A Resilience whose backoff is recorded rather than slept through."""
    slept: list[float] = []

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)

    defaults: dict[str, Any] = {
        "venue": "bingx",
        "account_id": 1,
        # Fast enough not to matter; the limiter's behaviour is not what these
        # tests are about.
        "limits": RateLimits(public_per_second=1000, read_per_second=1000, order_per_second=1000),
        "sleep": fake_sleep,
    }
    if clock is not None:
        defaults["clock"] = clock
    defaults.update(kwargs)
    return Resilience(**defaults), slept


def failing(*errors: BaseException) -> Callable[[], Awaitable[str]]:
    """A call that raises the given errors in order, then succeeds."""
    queue = list(errors)

    async def call() -> str:
        if queue:
            raise queue.pop(0)
        return "ok"

    return call


def counting() -> tuple[Callable[[], Awaitable[str]], list[int]]:
    calls: list[int] = []

    async def call() -> str:
        calls.append(1)
        raise TransientExchangeError("network")

    return call, calls


# -- writes ----------------------------------------------------------------


async def test_a_write_is_attempted_exactly_once() -> None:
    """The rule the whole module exists to protect.

    A timeout after transmit may mean the order is live. A second attempt is how
    one signal becomes two positions.
    """
    resilience, slept = make_resilience()
    call, calls = counting()

    with pytest.raises(TransientExchangeError):
        await resilience.write(call, name="create_order")

    assert len(calls) == 1
    assert slept == [], "a write must not back off and try again"


async def test_a_write_that_ends_ambiguously_still_runs_once() -> None:
    resilience, _ = make_resilience()
    attempts: list[int] = []

    async def call() -> str:
        attempts.append(1)
        raise AmbiguousResultError("timed out after transmit")

    with pytest.raises(AmbiguousResultError):
        await resilience.write(call, name="create_order")

    assert len(attempts) == 1


async def test_a_successful_write_returns_its_result() -> None:
    resilience, _ = make_resilience()

    async def call() -> str:
        return "order-id"

    assert await resilience.write(call, name="create_order") == "order-id"


# -- reads -----------------------------------------------------------------


async def test_a_read_retries_a_transient_failure_and_succeeds() -> None:
    resilience, slept = make_resilience()

    result = await resilience.read(
        EndpointClass.READ,
        failing(TransientExchangeError("blip"), TransientExchangeError("blip")),
        name="fetch_balance",
    )

    assert result == "ok"
    assert slept == [0.5, 1.0], "exponential backoff between attempts"


async def test_a_read_gives_up_after_the_configured_attempts() -> None:
    resilience, _ = make_resilience(retry=RetryPolicy(attempts=3))
    call, calls = counting()

    with pytest.raises(TransientExchangeError):
        await resilience.read(EndpointClass.READ, call, name="fetch_balance")

    assert len(calls) == 3


@pytest.mark.parametrize(
    "error",
    [
        InvalidOrderError("the venue refused the shape"),
        InsufficientFundsError("not enough margin"),
    ],
)
async def test_a_rejection_is_not_retried(error: Exception) -> None:
    """Repeating a rejected request just repeats the rejection."""
    resilience, slept = make_resilience()
    attempts: list[int] = []

    async def call() -> str:
        attempts.append(1)
        raise error

    with pytest.raises(type(error)):
        await resilience.read(EndpointClass.READ, call, name="fetch_balance")

    assert len(attempts) == 1
    assert slept == []


async def test_backoff_is_capped() -> None:
    resilience, slept = make_resilience(
        retry=RetryPolicy(attempts=5, initial_delay=1.0, max_delay=2.0, multiplier=10.0)
    )
    call, _ = counting()

    with pytest.raises(TransientExchangeError):
        await resilience.read(EndpointClass.READ, call, name="fetch_balance")

    assert slept == [1.0, 2.0, 2.0, 2.0]


async def test_the_venues_own_retry_after_wins_over_our_backoff() -> None:
    """Ignoring it is how a 429 becomes a longer 429."""
    resilience, slept = make_resilience()

    await resilience.read(
        EndpointClass.READ,
        failing(RateLimitedError("slow down", retry_after=3)),
        name="fetch_balance",
    )

    assert slept == [3.0]


# -- a ban -----------------------------------------------------------------


async def test_a_long_ban_stops_the_reads_until_it_is_over() -> None:
    """BingX 100410 on the demo account, 2026-09-13: banned for minutes, and every
    loop asked again inside the ban -- which is what the ban counts."""
    clock = FakeClock()
    resilience, slept = make_resilience(clock)
    calls: list[int] = []

    async def banned() -> str:
        calls.append(1)
        raise RateLimitedError("disabled period", retry_after=68)

    with pytest.raises(RateLimitedError):
        await resilience.read(EndpointClass.READ, banned, name="fetch_open_orders")
    assert calls == [1], "a ban is not retried in-line"
    assert slept == []
    assert resilience.cooling_down

    # Refused locally, without reaching the venue.
    ok, answered = counting_success()
    with pytest.raises(RateLimitedError, match="not sent"):
        await resilience.read(EndpointClass.READ, ok, name="fetch_order")
    assert answered == []

    clock.advance(68)
    assert await resilience.read(EndpointClass.READ, ok, name="fetch_order") == "ok"
    assert answered == [1]


async def test_a_ban_does_not_stop_a_write() -> None:
    """A stop that may not move is worse than one refused request."""
    clock = FakeClock()
    resilience, _ = make_resilience(clock)
    with pytest.raises(RateLimitedError):
        await resilience.read(
            EndpointClass.READ,
            failing(RateLimitedError("disabled period", retry_after=300)),
            name="fetch_open_orders",
        )

    async def place() -> str:
        return "order-id"

    assert await resilience.write(place, name="create_order") == "order-id"


async def test_a_ban_does_not_open_the_breaker() -> None:
    """An open breaker refuses writes too, which the cooldown exists not to do."""
    clock = FakeClock()
    resilience, _ = make_resilience(clock, breaker_policy=BreakerPolicy(failure_threshold=1))

    async def banned() -> str:
        raise RateLimitedError("disabled period", retry_after=300)

    with pytest.raises(RateLimitedError):
        await resilience.write(banned, name="cancel_order")
    assert resilience.breaker.state is BreakerState.CLOSED


def counting_success() -> tuple[Callable[[], Awaitable[str]], list[int]]:
    calls: list[int] = []

    async def call() -> str:
        calls.append(1)
        return "ok"

    return call, calls


# -- the breaker -----------------------------------------------------------


async def test_the_breaker_opens_after_repeated_transport_failures() -> None:
    clock = FakeClock()
    resilience, _ = make_resilience(
        clock, retry=RetryPolicy(attempts=1), breaker_policy=BreakerPolicy(failure_threshold=3)
    )
    call, calls = counting()

    for _ in range(3):
        with pytest.raises(TransientExchangeError):
            await resilience.read(EndpointClass.READ, call, name="fetch_balance")

    assert resilience.breaker.state is BreakerState.OPEN

    # The next call is denied without reaching the venue at all.
    with pytest.raises(ExchangeUnavailableError, match="circuit breaker is open"):
        await resilience.read(EndpointClass.READ, call, name="fetch_balance")
    assert len(calls) == 3


async def test_a_rejected_order_does_not_trip_the_breaker() -> None:
    """That is us being wrong, not the venue being down.

    Counting it would let one mis-sized order deny an entire account.
    """
    clock = FakeClock()
    resilience, _ = make_resilience(
        clock, retry=RetryPolicy(attempts=1), breaker_policy=BreakerPolicy(failure_threshold=2)
    )

    async def call() -> str:
        raise InvalidOrderError("below minimum")

    for _ in range(5):
        with pytest.raises(InvalidOrderError):
            await resilience.write(call, name="create_order")

    assert resilience.breaker.state is BreakerState.CLOSED
    assert resilience.breaker.failures == 0


async def test_a_success_resets_the_failure_count() -> None:
    clock = FakeClock()
    resilience, _ = make_resilience(
        clock, retry=RetryPolicy(attempts=1), breaker_policy=BreakerPolicy(failure_threshold=3)
    )
    call, _ = counting()

    for _ in range(2):
        with pytest.raises(TransientExchangeError):
            await resilience.read(EndpointClass.READ, call, name="fetch_balance")
    assert resilience.breaker.failures == 2

    await resilience.read(EndpointClass.READ, failing(), name="fetch_balance")
    assert resilience.breaker.failures == 0


def test_the_breaker_half_opens_once_the_recovery_window_passes() -> None:
    clock = FakeClock()
    breaker = CircuitBreaker(
        "bingx:1", policy=BreakerPolicy(failure_threshold=1, recovery_seconds=30), clock=clock
    )

    breaker.on_failure(TransientExchangeError("down"))
    assert breaker.state is BreakerState.OPEN
    with pytest.raises(ExchangeUnavailableError):
        breaker.before_call()

    clock.advance(30)
    assert breaker.state is BreakerState.HALF_OPEN
    breaker.before_call()  # one trial call is allowed through

    breaker.on_success()
    assert breaker.state is BreakerState.CLOSED


def test_a_failed_trial_call_reopens_the_breaker_immediately() -> None:
    """The venue is still down; a second trial is another wasted call."""
    clock = FakeClock()
    breaker = CircuitBreaker(
        "bingx:1", policy=BreakerPolicy(failure_threshold=5, recovery_seconds=30), clock=clock
    )

    for _ in range(5):
        breaker.on_failure(TransientExchangeError("down"))
    clock.advance(30)
    assert breaker.state is BreakerState.HALF_OPEN

    breaker.on_failure(TransientExchangeError("still down"))
    assert breaker.state is BreakerState.OPEN

    clock.advance(29)
    assert breaker.state is BreakerState.OPEN, "the recovery window restarts"


def test_an_ambiguous_result_counts_toward_the_breaker() -> None:
    """It means the transport is unwell, even though the order might be live."""
    clock = FakeClock()
    breaker = CircuitBreaker("bingx:1", policy=BreakerPolicy(failure_threshold=2), clock=clock)

    breaker.on_failure(AmbiguousResultError("timeout after transmit"))
    breaker.on_failure(AmbiguousResultError("timeout after transmit"))

    assert breaker.state is BreakerState.OPEN


def test_one_accounts_breaker_is_not_another_accounts() -> None:
    """A venue outage must not become a system outage for a healthy key."""
    first, _ = make_resilience(breaker_policy=BreakerPolicy(failure_threshold=1))
    second, _ = make_resilience(breaker_policy=BreakerPolicy(failure_threshold=1))

    first.breaker.on_failure(TransientExchangeError("down"))

    assert first.breaker.state is BreakerState.OPEN
    assert second.breaker.state is BreakerState.CLOSED


# -- buckets ---------------------------------------------------------------


def test_orders_get_their_own_slower_bucket() -> None:
    """A 429 on a ticker costs a delay; a 429 during a fill costs money."""
    limits = RateLimits()
    assert limits.per_second(EndpointClass.ORDER) < limits.per_second(EndpointClass.PUBLIC)
    assert limits.per_second(EndpointClass.ORDER) < limits.per_second(EndpointClass.READ)
