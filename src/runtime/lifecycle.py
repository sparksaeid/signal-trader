"""Process lifecycle: shutdown signalling and uninterruptible critical sections.

The critical-section registry exists for one reason: an in-flight ``createOrder``
must never be cancelled by shutdown. If it is, the exchange may still fill it
while the process is gone -- an untracked live position, which is the worst
failure this system can produce.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable
from typing import Any, TypeVar

from src.config.logging import get_logger

log = get_logger(__name__)

T = TypeVar("T")


class Lifecycle:
    def __init__(self) -> None:
        self.shutdown_event = asyncio.Event()
        self._critical: dict[int, dict[str, Any]] = {}
        self._idle = asyncio.Event()
        self._idle.set()
        self._seq = 0

    @property
    def shutting_down(self) -> bool:
        return self.shutdown_event.is_set()

    @property
    def pending_critical(self) -> list[dict[str, Any]]:
        return list(self._critical.values())

    def request_shutdown(self, reason: str = "signal") -> None:
        if not self.shutdown_event.is_set():
            log.info("shutdown.requested", reason=reason)
            self.shutdown_event.set()

    @contextlib.asynccontextmanager
    async def critical(self, name: str, **context: Any) -> AsyncIterator[None]:
        """Mark a block that shutdown must wait for."""
        self._seq += 1
        token = self._seq
        self._critical[token] = {"name": name, **context}
        self._idle.clear()
        try:
            yield
        finally:
            self._critical.pop(token, None)
            if not self._critical:
                self._idle.set()

    async def shield(self, coro: Awaitable[T], *, name: str, **context: Any) -> T:
        """Run ``coro`` inside a critical section, immune to cancellation."""
        async with self.critical(name, **context):
            return await asyncio.shield(asyncio.ensure_future(coro))

    async def drain(self, deadline_seconds: float = 20.0) -> bool:
        """Wait for critical sections to finish. Returns ``False`` on timeout."""
        if self._idle.is_set():
            return True
        log.info("shutdown.draining", pending=self.pending_critical, deadline=deadline_seconds)
        try:
            async with asyncio.timeout(deadline_seconds):
                await self._idle.wait()
        except TimeoutError:
            log.error("shutdown.drain_timeout", still_pending=self.pending_critical)
            return False
        return True
