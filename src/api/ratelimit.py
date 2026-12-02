"""A small in-process rate limiter, for the one endpoint that needs one.

Only ``POST /auth/telegram`` is guarded. Everything else already requires a valid
token, so the interesting surface is exactly the door.

**Why guard it at all, given the signature check.** Verifying ``initData`` is one
HMAC and is not expensive, but the endpoint is the only unauthenticated one in
the system, and an unauthenticated endpoint that answers differently for a valid
and an invalid payload is an oracle. Bounding the rate makes it a slow oracle,
and makes the audit trail readable when somebody starts knocking.

**In-process, deliberately.** This is a single-owner system on one box; a Redis
dependency to count to ten would be a service to operate, monitor and get wrong.
The window resets when the process restarts, which is the honest limitation: a
restart loop would reset it, and a restart loop is a bigger problem than this.
"""

from __future__ import annotations

import time
from collections import deque


class RateLimiter:
    """A fixed-capacity sliding window, keyed by caller.

    One deque of timestamps per key, trimmed on every check, so memory is bounded
    by callers seen in the window rather than by callers ever seen.
    """

    def __init__(self, *, limit: int, window_seconds: float) -> None:
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = {}

    def check(self, key: str, *, now: float | None = None) -> float | None:
        """Record an attempt. Returns seconds to wait if the caller is over.

        Returning the wait rather than a boolean lets the caller populate
        ``Retry-After``, which is the difference between a client that backs off
        and a client that hammers.
        """
        moment = now if now is not None else time.monotonic()
        hits = self._hits.setdefault(key, deque())

        cutoff = moment - self.window
        while hits and hits[0] <= cutoff:
            hits.popleft()

        if len(hits) >= self.limit:
            return round(hits[0] + self.window - moment, 3)

        hits.append(moment)
        # An empty deque left behind for a caller that has gone quiet is a small
        # leak repeated forever; drop the key instead.
        if not hits:  # pragma: no cover - defensive, deque always has our entry
            self._hits.pop(key, None)
        return None

    def reset(self) -> None:
        """Forget every caller. For tests, and for nothing else.

        Named rather than reached for through ``_hits``: a test that pokes at a
        private attribute breaks when the internals change, and the internals
        here are a detail.
        """
        self._hits.clear()

    def forget(self, key: str) -> None:
        """Clear a caller's history -- used after a *successful* sign-in.

        A person whose phone dropped the connection mid-handshake should not be
        locked out by their own retries. Only failures accumulate.
        """
        self._hits.pop(key, None)

    def prune(self, *, now: float | None = None) -> None:
        """Drop keys with nothing left in the window."""
        moment = now if now is not None else time.monotonic()
        cutoff = moment - self.window
        for key in list(self._hits):
            hits = self._hits[key]
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if not hits:
                del self._hits[key]


__all__ = ["RateLimiter"]
