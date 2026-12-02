"""The live event stream, per tenant.

One process serves many users, so one global sequence number would let a client
learn how busy somebody else's account is and would make replay meaningless. Each
owner has their own monotonic counter, their own bounded history and their own
subscribers. The reconnect protocol is unchanged: a client sends ``since_seq`` for
its own stream, and a gap older than the buffer is reported rather than papered
over.

The default owner id is ``0``, which keeps the single-owner tests and scripts
working without a second implementation.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from src.config.logging import get_logger

log = get_logger(__name__)

#: How many events are kept per owner for replay.
BUFFER = 200
#: Per-connection queue depth. Small: a client this far behind is not going to
#: catch up by being given more room, and the gap protocol handles it properly.
QUEUE = 64


@dataclass(frozen=True, slots=True)
class Event:
    """One thing that happened, addressable by that owner's sequence number."""

    seq: int
    type: str
    at: dt.datetime
    data: dict[str, Any] = field(default_factory=dict)

    def as_frame(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "type": self.type,
            "at": self.at.isoformat(),
            "data": self.data,
        }


class Subscription:
    """One connection's view of one owner's stream."""

    def __init__(self, hub: Hub, owner_id: int = 0) -> None:
        self._hub = hub
        self.owner_id = owner_id
        self._queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=QUEUE)
        self.dropped = 0

    def offer(self, event: Event) -> None:
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            self.dropped += 1

    async def next(self) -> Event:
        return await self._queue.get()

    def __enter__(self) -> Subscription:
        self._hub.attach(self)
        return self

    def __exit__(self, *_exc: object) -> None:
        self._hub.detach(self)


class Hub:
    """The fan-out point. One per process, held on ``app.state``."""

    def __init__(self, buffer: int = BUFFER) -> None:
        self._buffer = buffer
        self._seqs: dict[int, int] = {}
        self._history: dict[int, list[Event]] = {}
        self._subscribers: dict[int, set[Subscription]] = {}

    @property
    def seq(self) -> int:
        """The last sequence issued for the legacy owner (id 0)."""
        return self._seqs.get(0, 0)

    def seq_for(self, owner_id: int) -> int:
        return self._seqs.get(owner_id, 0)

    @property
    def subscribers(self) -> int:
        return sum(len(items) for items in self._subscribers.values())

    def attach(self, subscription: Subscription) -> None:
        self._subscribers.setdefault(subscription.owner_id, set()).add(subscription)

    def detach(self, subscription: Subscription) -> None:
        items = self._subscribers.get(subscription.owner_id)
        if items is not None:
            items.discard(subscription)
            if not items:
                self._subscribers.pop(subscription.owner_id, None)

    def publish(
        self, type_: str, data: dict[str, Any] | None = None, *, owner_id: int = 0
    ) -> Event:
        """Record an event for one owner and offer it to that owner's sockets."""
        seq = self._seqs.get(owner_id, 0) + 1
        self._seqs[owner_id] = seq
        event = Event(seq=seq, type=type_, at=dt.datetime.now(dt.UTC), data=data or {})

        history = self._history.setdefault(owner_id, [])
        history.append(event)
        if len(history) > self._buffer:
            del history[: len(history) - self._buffer]

        for subscriber in self._subscribers.get(owner_id, ()):
            subscriber.offer(event)
        return event

    def replay(self, since_seq: int, *, owner_id: int = 0) -> tuple[list[Event], bool]:
        """Events after ``since_seq`` for one owner, and whether any are missing."""
        current = self._seqs.get(owner_id, 0)
        history = self._history.get(owner_id, [])
        if since_seq > current:
            # The server restarted and this owner's counter began again at zero.
            return [], True
        if not history:
            return [], since_seq < current
        oldest = history[0].seq
        gapped = since_seq + 1 < oldest
        return [event for event in history if event.seq > since_seq], gapped

    def subscribe(self, *, owner_id: int = 0) -> Subscription:
        return Subscription(self, owner_id)


__all__ = ["BUFFER", "QUEUE", "Event", "Hub", "Subscription"]
