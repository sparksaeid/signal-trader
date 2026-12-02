"""The websocket half of the outbox, finally served.

Phase 6 built this seam and then deliberately left it empty. ``claim_due``
filters by transport, so a row addressed to ``websocket`` has been *waiting*
rather than failing five times into ``dead`` -- and the day something registers
a transport for it, the backlog delivers. That day is this one.

**Every notification is already the event stream.** Position opened, take-profit
hit, stop moved, order failed, kill switch engaged: each of those is written to
the outbox in the same transaction as the change it describes, which is exactly
the property a live feed needs and the hardest one to add afterwards. So the
Mini App's stream is not a second pipeline built alongside the notifications --
it is the same rows, delivered somewhere else.

That means the app and the phone cannot disagree. A take-profit that reached the
owner's Telegram and not their screen would be two systems with two opinions
about what happened; here there is one row, and two places it goes.

**Delivery is best-effort and says so.** A websocket frame goes to whoever is
connected right now; with nobody connected there is nothing to deliver to, and
the row is marked sent rather than retried forever. That is the honest semantic
for a live feed -- the screen is caught up by ``since_seq`` and by REST on the
next open, which is what those exist for. The Telegram row for the same event is
the durable copy, and it is a separate row.
"""

from __future__ import annotations

from src.api.hub import Hub
from src.config.logging import get_logger
from src.notifications.transport import Delivery

log = get_logger(__name__)


class WebsocketTransport:
    """Publishes a rendered notification onto the live hub."""

    def __init__(self, hub: Hub) -> None:
        self._hub = hub

    async def send(self, delivery: Delivery) -> None:
        """Publish. Never raises, and never retries.

        The payload travels alongside the rendered sentence rather than instead
        of it: the client renders its own card from the numbers, and the
        sentence is what a notification centre shows. Sending only the text
        would make the app parse Persian prose to find a trade id.
        """
        self._hub.publish(
            f"notification.{delivery.kind.value}",
            {
                "id": delivery.id,
                "kind": delivery.kind.value,
                "payload": delivery.payload,
                "text": delivery.message.text,
                "language": delivery.language.value,
                "correlation_id": delivery.correlation_id,
            },
            owner_id=delivery.owner_id,
        )
        log.debug(
            "ws.published",
            kind=delivery.kind.value,
            subscribers=self._hub.subscribers,
        )


__all__ = ["WebsocketTransport"]
