"""What a delivered notification is, and what going wrong looks like.

The dispatcher knows nothing about Telegram. It knows that a delivery either
happened, or failed in one of three ways that call for three different
responses:

* **try again later** -- the ordinary case, and the one the backoff exists for;
* **try again at a stated time** -- a venue that answered "not for 12 seconds".
  That is an instruction, not a failure, and counting it as one would let a busy
  minute exhaust a message's retries and throw it away;
* **never try again** -- the owner blocked the bot, the chat does not exist.
  Retrying that four more times achieves nothing except four more log lines.

Translating a vendor's exceptions into those three is each transport's job, and
it is the only thing that keeps ``aiogram`` out of the dispatcher.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from src.domain.enums import Language, NotificationKind, NotificationTransport
from src.notifications.render import Rendered


@dataclass(frozen=True, slots=True)
class Delivery:
    """One outbox row, rendered and ready to go out.

    Carries the payload as well as the finished message: a transport may want
    to attach something the sentence does not carry -- a close button needs the
    trade id -- and re-parsing the rendered text for it would be absurd.
    """

    id: int
    kind: NotificationKind
    payload: dict[str, Any]
    message: Rendered
    #: The tenant this row belongs to. The hub and any per-tenant transport key
    #: on it; it is never taken from a request.
    owner_id: int = 0
    #: Where it goes. A column on the row rather than something derived from the
    #: kind: the same event reaches Telegram and, once the Mini App exists, a
    #: websocket, and those are two rows rather than one row with two
    #: destinations.
    transport: NotificationTransport = NotificationTransport.TELEGRAM
    #: Which language it was rendered in. Carried so a transport can localise
    #: what the renderer did not -- the buttons under the message.
    language: Language = Language.FA
    correlation_id: str | None = None
    attempts: int = 0
    #: The owner has switched this kind off in the notifications sheet.
    #:
    #: Carried rather than applied at enqueue time, which is where it used to
    #: be. A muted kind wrote no row at all -- and because the dispatcher is
    #: also what tells the open Mini Apps that something changed, muting
    #: "position opened" in Telegram stopped the positions *screen* updating
    #: too. Where the owner is interrupted and whether their own app shows their
    #: own trades are different questions.
    muted: bool = False


class TransportError(Exception):
    """A delivery that did not happen, and what to do about it."""

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        permanent: bool = False,
    ) -> None:
        super().__init__(message)
        #: Seconds the venue asked us to wait. Not a failure -- an instruction.
        self.retry_after = retry_after
        #: Retrying cannot help. The row goes straight to ``dead``.
        self.permanent = permanent


class Transport(Protocol):
    """Somewhere a notification can be delivered."""

    async def send(self, delivery: Delivery) -> None:
        """Deliver, or raise :class:`TransportError`."""
        ...


@dataclass
class RecordingTransport:
    """A transport that keeps what it was given. For tests, and for a dry run.

    Not a mock: it is a complete implementation of the port, so a test that uses
    it exercises the same dispatcher code path production does, right up to the
    socket.
    """

    sent: list[Delivery] = field(default_factory=list)
    #: Raised on the next send, then cleared. Lets a test stage one failure
    #: without the transport having to be rewritten for each case.
    fail_with: TransportError | None = None
    #: Raised on *every* send until cleared, for the give-up-eventually case.
    always_fail_with: TransportError | None = None

    async def send(self, delivery: Delivery) -> None:
        if self.always_fail_with is not None:
            raise self.always_fail_with
        if self.fail_with is not None:
            error, self.fail_with = self.fail_with, None
            raise error
        self.sent.append(delivery)

    @property
    def texts(self) -> list[str]:
        return [item.message.text for item in self.sent]

    @property
    def kinds(self) -> list[NotificationKind]:
        return [item.kind for item in self.sent]


__all__ = ["Delivery", "RecordingTransport", "Transport", "TransportError"]
