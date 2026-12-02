"""The thing that empties the outbox.

Phase 5 wrote every notification into a table in the same transaction as the
state change it describes, and nothing drained it. This is the drain.

**The network call is outside the transaction.** Claiming a batch, sending it,
and recording the result are three separate transactions, because the middle one
is a call to Telegram over a proxy and this codebase does not hold a database
transaction open across a network call. The gap between claim and record is
covered by a lease -- ``next_attempt_at`` pushed into the future -- so the poll
one second later does not send the same message twice.

**At-least-once, and honest about it.** A process killed between "Telegram
accepted it" and "the row says sent" re-sends when the lease expires. Telegram
has no idempotency key, so the alternative is at-most-once, and a stop-loss
notification that silently never arrives is worse than one that arrives twice.
The ``dedupe_key`` on the enqueue side already removes the *common* duplicate --
the same fill delivered by the stream and the REST verification and the
reconciler -- so what remains is the rare one.

**Paced, because Telegram counts.** Every message in this system goes to one
chat, and Telegram throttles per chat. The limiter here is what turns a burst of
six take-profit fills into six delivered messages rather than four and a 429.

**Failures are triaged, not counted.** A "wait 12 seconds" is an instruction and
does not spend an attempt; a "you were blocked" is permanent and spends all of
them at once; anything else backs off exponentially and gives up after five,
loudly, into ``dead`` -- where a human can see it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

from aiolimiter import AsyncLimiter

from src.api.hub import Hub
from src.config.logging import get_logger
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import Language, NotificationTransport
from src.notifications.render import Renderer
from src.notifications.transport import Delivery, Transport, TransportError

log = get_logger(__name__)

#: How many rows one pass takes. Small: a batch is held under lease while it is
#: being sent, and a long batch means a long lease.
BATCH_SIZE = 20

#: How long the loop waits when there was nothing to do. A second of latency on
#: a notification is imperceptible; a tighter poll is a query per tick forever.
IDLE_SECONDS = 1.0

#: How long a claimed row is held aside while it is in flight. Comfortably
#: longer than a Telegram call and its retries, short enough that a crashed
#: process's backlog is not stuck for minutes.
LEASE_SECONDS = 60.0

#: Attempts before a notification is given up on and parked in ``dead``.
MAX_ATTEMPTS = 5

#: Telegram's own guidance for one chat is about one message a second sustained,
#: with bursts tolerated. Twenty a minute leaves room for a burst of fills and
#: still cannot trip the limit on its own.
RATE_PER_MINUTE = 20


class OutboxDispatcher:
    """Reads the outbox, renders each row, delivers it, records what happened."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        renderer: Renderer,
        transports: Mapping[NotificationTransport, Transport],
        *,
        batch_size: int = BATCH_SIZE,
        idle_seconds: float = IDLE_SECONDS,
        lease_seconds: float = LEASE_SECONDS,
        max_attempts: int = MAX_ATTEMPTS,
        rate_per_minute: int = RATE_PER_MINUTE,
        screens: Hub | None = None,
    ) -> None:
        self._uow = uow_factory
        self._renderer = renderer
        self._transports = dict(transports)
        #: Where the open Mini Apps listen. Not a transport: every delivery goes
        #: here, whatever its transport, because a screen that is open should
        #: not depend on which channel the owner happens to be notified through.
        self._screens = screens
        self._batch_size = batch_size
        self._idle = idle_seconds
        self._lease = lease_seconds
        self._max_attempts = max_attempts
        self._limiter = AsyncLimiter(max_rate=rate_per_minute, time_period=60)

    # -------------------------------------------------------------------- run

    async def run(self) -> None:
        """Poll until cancelled.

        A poll rather than a signal, for the same reason the execution worker
        polls: the write that produces work happens inside someone else's
        transaction, and an in-process notification fired before that commit
        would arrive before the row it describes exists.
        """
        if not self._transports:
            log.warning("outbox.no_transports", detail="nothing will be delivered")
            return
        log.info(
            "outbox.dispatcher_started",
            transports=[t.value for t in self._transports],
            batch=self._batch_size,
        )
        while True:
            try:
                delivered = await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                # The loop is the owner's only channel. It does not get to die
                # of one bad row; the supervisor is for the case where it cannot
                # make progress at all.
                log.exception("outbox.pass_failed")
                delivered = 0
            if delivered < self._batch_size:
                await asyncio.sleep(self._idle)

    async def drain(self, *, deadline_seconds: float = 5.0) -> int:
        """Empty what is due, or run out of time. Called on shutdown.

        The plan's shutdown order ends with "flush outbox" for a reason: the
        last thing that happened before a stop is usually the thing worth
        knowing about.
        """
        total = 0
        try:
            async with asyncio.timeout(deadline_seconds):
                while True:
                    delivered = await self.drain_once()
                    total += delivered
                    if delivered == 0:
                        break
        except TimeoutError:
            log.warning("outbox.drain_timeout", delivered=total)
        except Exception:
            log.exception("outbox.drain_failed", delivered=total)
        if total:
            log.info("outbox.drained", delivered=total)
        return total

    # ------------------------------------------------------------------ a pass

    async def drain_once(self) -> int:
        """Claim, send, record. Returns how many were delivered."""
        claimed, language = await self._claim()
        if not claimed:
            return 0

        delivered = 0
        for delivery in claimed:
            if await self._deliver(delivery, language):
                delivered += 1
        return delivered

    async def _claim(self) -> tuple[list[Delivery], Language]:
        """One transaction: take a batch, lease it, and read the owner's language.

        The language is read here rather than cached at startup so that changing
        it in the Mini App takes effect on the next notification rather than the
        next restart.
        """
        async with self._uow() as uow:
            rows = await uow.outbox.claim_due(self._batch_size, transports=list(self._transports))
            if not rows:
                return [], Language.FA
            owner = await uow.owners.get(uow.owner_id)
            language = owner.language if owner is not None else Language.FA
            # Read once per batch, here, for the same reason the language is:
            # changing it in the Mini App takes effect on the next notification
            # rather than the next restart.
            muted = await uow.defaults.muted_kinds(uow.owner_id)

            claimed = []
            for row in rows:
                uow.outbox.lease(row, seconds=self._lease)
                claimed.append(
                    Delivery(
                        id=int(row.id),
                        owner_id=int(row.owner_id),
                        kind=row.kind,
                        payload=dict(row.payload or {}),
                        message=self._renderer.notification(
                            row.kind, dict(row.payload or {}), language=language
                        ),
                        transport=row.transport,
                        language=language,
                        correlation_id=row.correlation_id,
                        attempts=row.attempts,
                        muted=row.kind in muted,
                    )
                )
            return claimed, language

    async def _deliver(self, delivery: Delivery, language: Language) -> bool:
        transport = self._transports.get(delivery.transport)
        if transport is None:  # pragma: no cover - claim_due filters on this
            return False

        # **Every delivery also goes to the open screens.**
        #
        # `NotificationTransport.WEBSOCKET` existed, `WebsocketTransport` was
        # written and registered -- and not one of the twenty `outbox.enqueue`
        # call sites in this codebase ever passed a transport, so every row was
        # TELEGRAM and the websocket transport was never once invoked. The
        # consequence was the whole live feed: no `notification.*` frame ever
        # reached the Mini App, so the socket's catch-all branch -- the one that
        # refetches `/trades` when a position opens, a target fills, a stop
        # moves or a position closes -- was dead code in production. The owner
        # watched a header that said "live" while a trade opened, scaled out and
        # closed without a pixel changing, and closing and reopening the app was
        # the only way to see any of it.
        #
        # Here rather than as a second outbox row, and the difference matters:
        # a second row would double the queue, double `pending_notifications` on
        # the dashboard forever, and -- because the rate limiter below is one
        # limiter shared by every transport -- put the screen's updates behind
        # Telegram's twenty-a-minute budget. A live feed throttled to twenty a
        # minute is not a live feed.
        #
        # Outside the limiter, and before the send, for the same reason. The row
        # exists only because the transaction that produced it committed, so
        # publishing from here keeps the outbox's ordering guarantee: the client
        # cannot be told to refetch something that is not there yet.
        #
        # Only on the first attempt. A Telegram retry must not re-publish; the
        # invalidation is idempotent, but four extra refetches per failed send
        # is exactly the storm this file's polling design avoids elsewhere.
        if delivery.attempts == 0:
            self._to_the_screens(delivery)

        if delivery.muted:
            # Not sent, and not a failure. The screens have already been told;
            # this is only about not interrupting the owner in Telegram.
            async with self._uow() as uow:
                row = await uow.outbox.get(delivery.id)
                if row is not None:
                    await uow.outbox.mark_sent(row)
            log.debug("outbox.muted", outbox_id=delivery.id, kind=delivery.kind.value)
            return True

        try:
            async with self._limiter:
                await transport.send(delivery)
        except TransportError as exc:
            await self._record_failure(delivery, exc)
            return False
        except Exception as exc:
            await self._record_failure(delivery, TransportError(repr(exc)))
            return False

        async with self._uow() as uow:
            row = await uow.outbox.get(delivery.id)
            if row is not None:
                await uow.outbox.mark_sent(row)
        log.info(
            "outbox.sent",
            outbox_id=delivery.id,
            kind=delivery.kind.value,
            language=language.value,
            correlation_id=delivery.correlation_id,
        )
        return True

    def _to_the_screens(self, delivery: Delivery) -> None:
        """Tell the open Mini Apps that something changed. Never fails a send.

        The hub is in-process and synchronous, and a subscriber that raises is a
        bug in the hub rather than a reason to park a notification in ``dead``
        and stop telling the owner their stop was hit.
        """
        if self._screens is None:
            return
        try:
            self._screens.publish(
                f"notification.{delivery.kind.value}",
                {
                    "id": delivery.id,
                    "kind": delivery.kind.value,
                    "payload": delivery.payload,
                    "correlation_id": delivery.correlation_id,
                },
            )
        except Exception as exc:  # pragma: no cover - a hub that raises is a bug
            log.warning("outbox.publish_failed", outbox_id=delivery.id, error=str(exc))

    async def _record_failure(self, delivery: Delivery, error: TransportError) -> None:
        async with self._uow() as uow:
            row = await uow.outbox.get(delivery.id)
            if row is None:  # pragma: no cover - the row was claimed a moment ago
                return
            if error.retry_after is not None:
                uow.outbox.defer(row, seconds=error.retry_after)
                log.info(
                    "outbox.deferred",
                    outbox_id=delivery.id,
                    kind=delivery.kind.value,
                    retry_after=error.retry_after,
                )
                return
            if error.permanent:
                uow.outbox.mark_dead(row, error=str(error))
                log.error(
                    "outbox.dead",
                    outbox_id=delivery.id,
                    kind=delivery.kind.value,
                    error=str(error),
                    detail="retrying cannot help; a human has to look",
                )
                return
            await uow.outbox.mark_failed(row, error=str(error), max_attempts=self._max_attempts)
            log.warning(
                "outbox.failed",
                outbox_id=delivery.id,
                kind=delivery.kind.value,
                attempts=row.attempts,
                status=row.status.value,
                error=str(error),
            )


class NullTransport:
    """Delivers nothing, successfully.

    For a process started with no bot token: the rows are still written, still
    rendered, and still marked sent, so nothing accumulates and the failure --
    "there is no bot configured" -- is reported once at startup rather than five
    times per notification.
    """

    def __init__(self, reason: str) -> None:
        self._reason = reason

    async def send(self, delivery: Delivery) -> None:
        log.info(
            "outbox.discarded",
            outbox_id=delivery.id,
            kind=delivery.kind.value,
            reason=self._reason,
        )


__all__ = [
    "BATCH_SIZE",
    "IDLE_SECONDS",
    "LEASE_SECONDS",
    "MAX_ATTEMPTS",
    "RATE_PER_MINUTE",
    "NullTransport",
    "OutboxDispatcher",
]
