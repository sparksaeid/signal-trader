"""Rate limiting, retry and circuit breaking, applied per account.

ccxt has its own rate limiter and it stays on. This sits above it and answers
three questions ccxt's cannot:

* **Which account?** Venue limits are per API key. Three accounts sharing one
  ccxt-shaped bucket would either throttle each other or, together, exceed the
  key limit. Each account gets its own limiter.
* **Which kind of call?** Venues price order placement separately from market
  data, and an order rejected for rate limiting during a fill is far more
  expensive than a delayed ticker. Orders get their own, slower bucket.
* **Is this venue answering at all?** A breaker denies further calls after
  repeated transport failures, and it denies them for *this account only* -- a
  venue outage must not become a system outage while the other accounts are
  fine.

The rule that matters most is the one this module refuses to break: **a write is
never retried.** :meth:`Resilience.write` runs the call exactly once. If the
answer is a timeout, the order may well be live, and asking again is how the
reference projects produced double fills. The caller gets
:class:`~src.exchanges.errors.AmbiguousResultError` and reconciles by client
order id instead.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TypeVar

from aiolimiter import AsyncLimiter

from src.config.logging import get_logger
from src.domain.enums import BreakerState
from src.exchanges.errors import (
    AmbiguousResultError,
    ExchangeUnavailableError,
    RateLimitedError,
    TransientExchangeError,
    is_retryable,
)

log = get_logger(__name__)

T = TypeVar("T")

#: A clock, so tests can advance time without sleeping through it.
Clock = Callable[[], float]


class EndpointClass(StrEnum):
    """Which bucket a call is billed to."""

    #: Tickers, order books, markets. Cheap, and unauthenticated.
    PUBLIC = "public"
    #: Balances, positions, order and trade history.
    READ = "read"
    #: Anything that creates, amends or cancels an order.
    ORDER = "order"


@dataclass(frozen=True, slots=True)
class RateLimits:
    """Requests per second, per account, per bucket.

    The defaults are deliberately well under every published venue cap. This
    system places a handful of orders a minute at peak; there is nothing to gain
    from running near a limit, and a 429 during a fill is expensive in a way a
    slightly slower ticker is not.
    """

    public_per_second: float = 8.0
    read_per_second: float = 5.0
    order_per_second: float = 3.0

    def per_second(self, endpoint: EndpointClass) -> float:
        return {
            EndpointClass.PUBLIC: self.public_per_second,
            EndpointClass.READ: self.read_per_second,
            EndpointClass.ORDER: self.order_per_second,
        }[endpoint]


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How a *read* is retried. Writes are not covered by this and never are."""

    attempts: int = 3
    initial_delay: float = 0.5
    max_delay: float = 8.0
    multiplier: float = 2.0

    def delay_for(self, attempt: int) -> float:
        """Exponential backoff, capped. ``attempt`` is 1-based."""
        return min(self.initial_delay * (self.multiplier ** (attempt - 1)), self.max_delay)


@dataclass(frozen=True, slots=True)
class BreakerPolicy:
    #: Consecutive transport failures before the account is cut off.
    failure_threshold: int = 5
    #: How long to stay open before letting one call through to test the water.
    recovery_seconds: float = 30.0


class CircuitBreaker:
    """Stops hammering a venue that is not answering.

    Only *transport* failures count. A rejected order, a bad signature or a
    below-minimum size is not the venue being down -- it is us being wrong -- and
    counting those would let one mis-sized order deny the whole account.
    """

    def __init__(
        self,
        name: str,
        *,
        policy: BreakerPolicy | None = None,
        clock: Clock = time.monotonic,
    ) -> None:
        self.name = name
        self.policy = policy or BreakerPolicy()
        self._clock = clock
        self._state = BreakerState.CLOSED
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def state(self) -> BreakerState:
        """Reading the state also performs the timed transition to half-open.

        There is no background task to move it: a breaker that nothing is asking
        about does not need to change, and a timer would be one more thing to
        supervise.
        """
        if (
            self._state is BreakerState.OPEN
            and self._opened_at is not None
            and self._clock() - self._opened_at >= self.policy.recovery_seconds
        ):
            self._state = BreakerState.HALF_OPEN
        return self._state

    @property
    def failures(self) -> int:
        return self._failures

    def before_call(self) -> None:
        """Raise if the circuit is open. Called before every attempt."""
        if self.state is BreakerState.OPEN:
            remaining = self.policy.recovery_seconds - (self._clock() - (self._opened_at or 0.0))
            raise ExchangeUnavailableError(
                f"circuit breaker is open after {self._failures} consecutive failures; "
                f"retrying in {max(remaining, 0.0):.0f}s",
                venue=self.name,
            )

    def on_success(self) -> None:
        if self._state is not BreakerState.CLOSED:
            log.info("breaker.closed", breaker=self.name, after_failures=self._failures)
        self._state = BreakerState.CLOSED
        self._failures = 0
        self._opened_at = None

    def on_failure(self, exc: BaseException) -> None:
        """Count a failure, but only the kind that means the venue is unwell."""
        if not isinstance(exc, TransientExchangeError | AmbiguousResultError):
            return

        self._failures += 1
        # A failure while testing the water reopens immediately: the venue is
        # still down, and a second trial would just be another wasted call.
        if self._state is BreakerState.HALF_OPEN or self._failures >= self.policy.failure_threshold:
            was = self._state
            self._state = BreakerState.OPEN
            self._opened_at = self._clock()
            if was is not BreakerState.OPEN:
                log.warning(
                    "breaker.opened",
                    breaker=self.name,
                    failures=self._failures,
                    reason=type(exc).__name__,
                )

    def reset(self) -> None:
        self.on_success()


@dataclass
class Resilience:
    """One account's rate limiters, retry policy and breaker.

    Held by the adapter and wrapped around every call it makes, so no call site
    has to remember any of it.
    """

    venue: str
    account_id: int
    limits: RateLimits = field(default_factory=RateLimits)
    retry: RetryPolicy = field(default_factory=RetryPolicy)
    breaker_policy: BreakerPolicy = field(default_factory=BreakerPolicy)
    clock: Clock = time.monotonic
    #: Injected in tests so backoff does not cost wall-clock seconds.
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep

    _limiters: dict[EndpointClass, AsyncLimiter] = field(init=False, default_factory=dict)
    _breaker: CircuitBreaker = field(init=False)
    #: Until when the venue has told this account to stay away. See :meth:`_cool`.
    _cooldown_until: float = field(init=False, default=0.0)

    def __post_init__(self) -> None:
        for endpoint in EndpointClass:
            rate = self.limits.per_second(endpoint)
            # A one-second window rather than a large burst: this system has no
            # burst to absorb, and a burst allowance is how a limiter lets you
            # trip the venue's limit while believing it did not.
            self._limiters[endpoint] = AsyncLimiter(max_rate=rate, time_period=1.0)
        self._breaker = CircuitBreaker(
            f"{self.venue}:{self.account_id}", policy=self.breaker_policy, clock=self.clock
        )

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    async def read(
        self,
        endpoint: EndpointClass,
        call: Callable[[], Awaitable[T]],
        *,
        name: str,
    ) -> T:
        """Run a read, retrying transient failures.

        Safe to retry because a read has no effect. Anything that is not
        transient -- a rejection, an auth failure, an unknown symbol -- is raised
        on the first attempt, since repeating it would just repeat the rejection.
        """
        last: BaseException | None = None
        for attempt in range(1, self.retry.attempts + 1):
            self._refuse_while_cooling(name)
            self._breaker.before_call()
            try:
                async with self._limiters[endpoint]:
                    result = await call()
            except Exception as exc:
                banned = self._cool(exc)
                if not banned:
                    self._breaker.on_failure(exc)
                last = exc
                if banned or not is_retryable(exc) or attempt == self.retry.attempts:
                    raise
                delay = self._backoff(exc, attempt)
                log.warning(
                    "exchange.retry",
                    venue=self.venue,
                    account_id=self.account_id,
                    call=name,
                    attempt=attempt,
                    of=self.retry.attempts,
                    delay_s=round(delay, 2),
                    error=type(exc).__name__,
                )
                await self.sleep(delay)
            else:
                self._breaker.on_success()
                return result

        # Unreachable: the loop either returns or raises. Kept so the type is
        # honest rather than depending on the reader trusting the loop.
        raise last or RuntimeError("retry loop ended without a result")

    async def write(
        self,
        call: Callable[[], Awaitable[T]],
        *,
        name: str,
    ) -> T:
        """Run a state-changing call **exactly once**.

        There is no retry here and there must never be one. A write that times
        out may already have taken effect; the honest answer is
        :class:`AmbiguousResultError`, which the caller resolves by asking the
        venue about the client order id it committed beforehand.
        """
        # Not refused while cooling down, deliberately. A read skipped during a
        # ban is retried by the next reconcile pass; a stop that is not moved or
        # a close that is not sent is money, and one request that the venue
        # refuses costs less than a position nobody was allowed to protect.
        self._breaker.before_call()
        try:
            async with self._limiters[EndpointClass.ORDER]:
                result = await call()
        except Exception as exc:
            if not self._cool(exc):
                self._breaker.on_failure(exc)
            raise
        self._breaker.on_success()
        return result

    def _cool(self, exc: BaseException) -> bool:
        """Start a cooldown when the venue asks for a pause longer than a retry.

        **BingX bans an account's endpoints for minutes, and asking during the ban
        is what the ban is counting.** On the client's demo account, a limit
        entry filling in four pieces re-placed its stop and targets four times and
        verified each order over REST; the venue answered 100410 -- "in the
        disabled period, unblocked after ..." -- and the reconciler, the order
        verifications and the mark poll went on asking every few seconds for the
        next five minutes. Twice in one evening.

        A short Retry-After is still honoured in-line by :meth:`_backoff`. This
        is for the long one: every read on this account fails fast, locally,
        until the venue's own time is up. Returns whether ``exc`` was one; such
        an error is not counted by the breaker, which would otherwise open and
        refuse the *writes* this cooldown deliberately lets through.
        """
        if not isinstance(exc, RateLimitedError):
            return False
        retry_after = exc.context.get("retry_after")
        if not isinstance(retry_after, int | float) or retry_after <= self.retry.max_delay:
            return False
        until = self.clock() + float(retry_after)
        if until > self._cooldown_until:
            if self._cooldown_until <= self.clock():
                log.warning(
                    "exchange.cooling_down",
                    venue=self.venue,
                    account_id=self.account_id,
                    seconds=round(float(retry_after), 1),
                )
            self._cooldown_until = until
        return True

    def _refuse_while_cooling(self, name: str) -> None:
        remaining = self._cooldown_until - self.clock()
        if remaining > 0:
            raise RateLimitedError(
                f"the venue asked this account to pause; {name} not sent, {remaining:.0f}s left",
                venue=self.venue,
                retry_after=round(remaining, 1),
            )

    @property
    def cooling_down(self) -> bool:
        """Whether reads are being refused locally right now."""
        return self._cooldown_until > self.clock()

    def _backoff(self, exc: BaseException, attempt: int) -> float:
        """Honour the venue's own Retry-After when it gives one."""
        if isinstance(exc, RateLimitedError):
            retry_after = exc.context.get("retry_after")
            if isinstance(retry_after, int | float) and retry_after > 0:
                return min(float(retry_after), self.retry.max_delay)
        return self.retry.delay_for(attempt)
