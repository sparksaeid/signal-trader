"""The error vocabulary the rest of the system is allowed to see.

Every ccxt exception is normalised into one of these before it leaves the
exchange layer. Upper layers never catch a ccxt type, which is what keeps the
venue-specific mess -- and the differences between two venues' mess -- from
leaking into the risk engine and the executor.

The distinction that matters most is :class:`AmbiguousResultError`. A timeout
after the request was transmitted is *not* a failure: the order may well be
live. Treating it as failure and retrying is how the reference projects produced
double fills. It gets its own type so it can never be handled as "it didn't
work".
"""

from __future__ import annotations

from typing import Any


class ExchangeError(Exception):
    """Base for everything this layer raises."""

    def __init__(self, message: str, *, venue: str | None = None, **context: Any) -> None:
        super().__init__(message)
        self.message = message
        self.venue = venue
        self.context = context

    def __str__(self) -> str:
        parts = [self.message]
        if self.venue:
            parts.append(f"venue={self.venue}")
        parts.extend(f"{k}={v}" for k, v in self.context.items())
        return " | ".join(parts)


# --------------------------------------------------------------------------
# Retryable: the request did not reach the venue, or the venue asked us to wait
# --------------------------------------------------------------------------


class TransientExchangeError(ExchangeError):
    """A network blip, a 5xx, a rate limit. Safe to retry a *read*."""


class RateLimitedError(TransientExchangeError):
    """The venue asked us to slow down."""


class ExchangeUnavailableError(TransientExchangeError):
    """Maintenance or an outage."""


class NoMarketPriceError(ExchangeError):
    """The venue answered, but has no live quote for this symbol.

    Distinct from :class:`ExchangeUnavailableError`: the bridge is up and the
    terminal replied; the account simply has no tick for this instrument (a
    live account can stream gold while USDCAD/GBPNZD stay silent). The trade is
    denied ``no_market_price`` -- one row, not a retry loop that blames the
    exchange for being down.
    """


# --------------------------------------------------------------------------
# Ambiguous: the request may or may not have taken effect
# --------------------------------------------------------------------------


class AmbiguousResultError(ExchangeError):
    """The outcome is unknown and only the venue can settle it.

    Never retried blindly. The caller marks the order ``UNKNOWN`` and reconciles
    it by ``clientOrderId``, which exists precisely so this question is always
    answerable.
    """


# --------------------------------------------------------------------------
# Terminal: the request reached the venue and was refused
# --------------------------------------------------------------------------


class AuthError(ExchangeError):
    """Bad key, bad signature, or a clock too far out of step."""


class PermissionDeniedError(ExchangeError):
    """Valid credentials without the permission this call needs."""


class InsufficientFundsError(ExchangeError):
    """Not enough margin. A sizing problem, not a retry problem."""


class InvalidOrderError(ExchangeError):
    """The venue rejected the order's shape."""


class MinNotionalError(InvalidOrderError):
    """Below the venue's minimum tradable size.

    Distinct from a generic invalid order because the risk engine can act on it:
    drop the smallest ladder rung and re-derive, rather than abandoning the trade.
    """


class PrecisionError(InvalidOrderError):
    """A price or quantity that does not sit on the venue's grid.

    Should be unreachable: every value passes through the adapter's rounding
    first. Reaching it means the symbol's cached spec is stale.
    """


class SymbolNotSupportedError(ExchangeError):
    """The venue does not list this market."""


class NotSupportedError(ExchangeError):
    """The venue cannot do this at all.

    Raised where a capability is missing rather than silently degrading -- a
    stop-loss that quietly does not exist is the failure mode this whole project
    is built to avoid.
    """


class OrderNotFoundError(ExchangeError):
    """No such order. During reconciliation this is an answer, not a problem."""


class PositionGoneError(InvalidOrderError):
    """A reduce-only order refused because the position it protects is gone.

    An answer, not an alarm. BingX says ``109420 position not exist`` when a
    stop or target is sent for a position that has just closed -- the stop the
    venue attached to the entry fired, or the owner closed it in the venue's own
    app -- and the venue cancels our other protective orders at the same moment.
    Reported as an ordinary failure, it produced five "order failed" messages
    and a "position without protection" alert, in a row, for positions that no
    longer existed (trades 25, 26 and 51 on 2026-09-14/15).
    """


#: Retrying any of these would just repeat a rejection.
TERMINAL_ERRORS: tuple[type[ExchangeError], ...] = (
    AuthError,
    PermissionDeniedError,
    InsufficientFundsError,
    InvalidOrderError,
    SymbolNotSupportedError,
    NotSupportedError,
    OrderNotFoundError,
    PositionGoneError,
)


def is_retryable(exc: BaseException) -> bool:
    """Whether a *read* may be retried.

    Deliberately says nothing about writes. An order-creating call is never
    retried on the strength of the error type alone -- see
    :class:`AmbiguousResultError`.
    """
    return isinstance(exc, TransientExchangeError)
