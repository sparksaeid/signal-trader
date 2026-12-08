"""Daily counters, the notification outbox, audit log and idempotency keys."""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert

from src.db.base import utcnow
from src.db.models.ops import (
    AuditLog,
    DailyCounter,
    DailyStat,
    IdempotencyKey,
    NotificationOutbox,
)
from src.db.models.owner import OwnerDefaults
from src.db.repositories.base import OwnerScopedRepository, Repository
from src.domain.enums import (
    SILENCEABLE,
    AuditActor,
    NotificationKind,
    NotificationTransport,
    OutboxStatus,
)


class DailyStatRepository(OwnerScopedRepository):
    """Per-account daily counters -- and the lock the pre-trade gates serialise on.

    Every gate evaluation begins by taking this row ``FOR UPDATE``. That single
    lock is what turns "two signals arrive at the same moment" from a race into a
    queue: the second waits, then sees the first one's counters. The reference
    read its counters with no lock and let both trades through.
    """

    model: ClassVar[type[DailyStat]] = DailyStat

    async def get_for_update(
        self, *, exchange_account_id: int, stat_date: dt.date, timezone: str = "UTC"
    ) -> DailyStat:
        """Fetch (creating if needed) and lock the row for this transaction.

        The upsert runs first so the lock always has something to take; without
        it, the very first trade of the day would race on INSERT instead.
        """
        await self.session.execute(
            insert(DailyStat)
            .values(
                owner_id=self.owner_id,
                exchange_account_id=exchange_account_id,
                stat_date=stat_date,
                timezone=timezone,
            )
            .on_conflict_do_nothing(index_elements=["exchange_account_id", "stat_date"])
        )
        stmt = (
            self.scoped()
            .where(
                DailyStat.exchange_account_id == exchange_account_id,
                DailyStat.stat_date == stat_date,
            )
            .with_for_update()
        )
        row = (await self.session.execute(stmt)).scalar_one()
        return row

    async def for_date(self, *, exchange_account_id: int, stat_date: dt.date) -> DailyStat | None:
        """Today's counters, read without locking anything.

        The gates take this row ``FOR UPDATE``; a report must not. Locking it to
        answer ``/status`` would make reading the dashboard able to delay a
        trade, which is exactly backwards.
        """
        stmt = self.scoped().where(
            DailyStat.exchange_account_id == exchange_account_id,
            DailyStat.stat_date == stat_date,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def record_close(
        self, stat: DailyStat, *, pnl: Decimal, fees: Decimal, was_stop: bool
    ) -> None:
        stat.realized_pnl_usd += pnl
        stat.fees_usd += fees
        if was_stop:
            stat.sl_count += 1
        else:
            stat.tp_count += 1


class DailyCounterRepository(OwnerScopedRepository):
    """Named per-day counters that outlive the process.

    One row per (owner, name, day), created on first use. The increment is a
    single ``INSERT ... ON CONFLICT DO UPDATE``, so a lost update is not
    possible even though the read that precedes it is a separate statement.
    """

    model: ClassVar[type[DailyCounter]] = DailyCounter

    async def get_count(self, *, name: str, day: dt.date) -> int:
        """Today's number, or zero if nothing has been counted yet."""
        stmt = self.scoped(DailyCounter.count).where(
            DailyCounter.name == name, DailyCounter.day == day
        )
        return int((await self.session.execute(stmt)).scalar_one_or_none() or 0)

    async def increment(self, *, name: str, day: dt.date, by: int = 1) -> int:
        """Add to the counter and return its new value.

        Upsert rather than read-modify-write: the row may not exist, and two
        callers arriving at the same moment must not each insert one.
        """
        stmt = (
            insert(DailyCounter)
            .values(owner_id=self.owner_id, name=name, day=day, count=by)
            .on_conflict_do_update(
                index_elements=["owner_id", "name", "day"],
                set_={"count": DailyCounter.count + by},
            )
            .returning(DailyCounter.count)
        )
        return int((await self.session.execute(stmt)).scalar_one())


class NotificationOutboxRepository(OwnerScopedRepository):
    """Transactional outbox.

    A notification is enqueued in the same transaction as the state change it
    describes, so the two cannot disagree: no message about a trade that rolled
    back, and no silent position because a send failed.
    """

    model: ClassVar[type[NotificationOutbox]] = NotificationOutbox

    #: The owner's muted kinds, read once per unit of work.
    #:
    #: Cached because a single trade enqueues several notifications and none of
    #: them should cost a second query for a list that cannot change inside one
    #: transaction. ``None`` means "not read yet", which is distinct from "read,
    #: and nothing is muted".
    _muted: frozenset[str] | None = None

    async def _is_muted(self, kind: NotificationKind) -> bool:
        """Whether the owner has switched this kind off.

        Only kinds in :data:`~src.domain.enums.SILENCEABLE` can be, and the
        check is here rather than only in the API because this is the last
        place before the row is written. A preference enforced only at the
        screen that sets it is a preference that stops working the moment
        anything else calls ``enqueue``.
        """
        if kind not in SILENCEABLE:
            return False
        if self._muted is None:
            row = await self.session.get(OwnerDefaults, self.owner_id)
            self._muted = (
                frozenset(row.muted_notifications or ()) if row is not None else frozenset()
            )
        return kind.value in self._muted

    async def enqueue(
        self,
        *,
        kind: NotificationKind,
        payload: dict[str, Any],
        transport: NotificationTransport = NotificationTransport.TELEGRAM,
        dedupe_key: str | None = None,
        correlation_id: str | None = None,
    ) -> NotificationOutbox | None:
        """Queue a notification.

        ``None`` means an identical one already is queued. That is "nothing to
        send" to every caller, and it is not an error.

        **Muting no longer happens here**, and that was a real defect rather
        than a tidy-up. This returned ``None`` before the insert, so a kind the
        owner had switched off in the notifications sheet wrote no row at all --
        and since the dispatcher is also what tells the open Mini Apps that
        something changed, silencing "position opened" in Telegram silenced the
        positions *screen* as well. A preference about where the owner is
        interrupted is not a preference about whether their own app shows their
        own trades. The mute is applied on the Telegram path instead; see
        ``Delivery.muted``.
        """
        base = insert(NotificationOutbox).values(
            owner_id=self.owner_id,
            kind=kind,
            transport=transport,
            payload=payload,
            dedupe_key=dedupe_key,
            correlation_id=correlation_id,
            status=OutboxStatus.PENDING,
        )
        # ON CONFLICT has to be applied before RETURNING: the returning clause
        # produces a different statement type that no longer accepts it.
        if dedupe_key is not None:
            base = base.on_conflict_do_nothing(
                index_elements=["dedupe_key"],
                # The index is partial (WHERE dedupe_key IS NOT NULL), so the
                # predicate has to be repeated here or PostgreSQL cannot match
                # the conflict target to it.
                index_where=NotificationOutbox.dedupe_key.is_not(None),
            )
        return (await self.session.execute(base.returning(NotificationOutbox))).scalar_one_or_none()

    async def has_dedupe_key(self, dedupe_key: str) -> bool:
        """Whether this exact notification was already written.

        Used by the reconciler before it sends a close the ordinary close path
        may have missed: a duplicate key is a duplicate message, and a message
        that says "corrected" about a close nobody was ever told about is
        worse than either.
        """
        stmt = self.scoped(NotificationOutbox.id).where(NotificationOutbox.dedupe_key == dedupe_key)
        return (await self.session.execute(stmt)).scalar_one_or_none() is not None

    async def release_dedupe_key(self, dedupe_key: str, *, suffix: str) -> None:
        """Let a spent key be used again, keeping the row that spent it.

        For a notification that turned out to be untrue: a position announced as
        closed that was still open spent ``closed:<id>``, and the day it really
        closes, that message would be dropped as a duplicate of the false one.
        The old row is renamed rather than deleted -- it was sent, and the
        history of what the owner was told stays whole.
        """
        await self.session.execute(
            update(NotificationOutbox)
            .where(
                NotificationOutbox.owner_id == self.owner_id,
                NotificationOutbox.dedupe_key == dedupe_key,
            )
            .values(dedupe_key=f"{dedupe_key}:{suffix}")
        )

    async def claim_due(
        self,
        limit: int = 20,
        *,
        transports: Sequence[NotificationTransport] | None = None,
    ) -> Sequence[NotificationOutbox]:
        """Take the next due batch, skipping anything another worker holds.

        ``transports`` is how a row survives a dispatcher that cannot deliver it.
        The websocket transport does not exist until the Mini App does, and a
        row for it must be left alone rather than claimed and failed five times
        into ``dead`` -- so the dispatcher claims only what it can actually send,
        and phase 7 delivers the backlog the day it registers its transport.
        """
        stmt = (
            self.scoped()
            .where(
                NotificationOutbox.status.in_([OutboxStatus.PENDING, OutboxStatus.FAILED]),
                NotificationOutbox.next_attempt_at <= utcnow(),
            )
            .order_by(NotificationOutbox.next_attempt_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        if transports is not None:
            stmt = stmt.where(NotificationOutbox.transport.in_(list(transports)))
        return (await self.session.execute(stmt)).scalars().all()

    async def count_pending(self) -> int:
        """How many notifications are queued and not yet delivered.

        Shown in ``/status``. A number that is not zero and not falling means
        the owner is being told less than the system knows.
        """
        stmt = (
            self.scoped(func.count())
            .select_from(NotificationOutbox)
            .where(NotificationOutbox.status.in_([OutboxStatus.PENDING, OutboxStatus.FAILED]))
        )
        return int((await self.session.execute(stmt)).scalar_one())

    async def count_by_status(self, status: OutboxStatus) -> int:
        """How many rows are in one state.

        Added for ``dead``, which is the one nothing retries automatically. A
        number above zero there is a message the owner was supposed to receive
        and did not, sitting still until a person runs the retry script -- and
        until this, the only way to learn that was to go and look.
        """
        stmt = (
            self.scoped(func.count())
            .select_from(NotificationOutbox)
            .where(NotificationOutbox.status == status)
        )
        return int((await self.session.execute(stmt)).scalar_one())

    def lease(self, item: NotificationOutbox, *, seconds: float) -> None:
        """Hold a claimed row aside while it is being delivered.

        Sending is a network call, and this codebase does not make network calls
        inside a database transaction -- so the claim commits before the send
        and the row is unlocked while it is in flight. The lease is what stops
        the next poll, one second later, from picking it up and sending it
        again.

        A process that dies mid-send therefore re-sends once the lease expires.
        That is at-least-once, which is the only honest guarantee available:
        Telegram has no idempotency key, so exactly-once would mean choosing
        at-most-once instead, and a notification that silently never arrives is
        the worse failure. The ``dedupe_key`` on the enqueue side removes the
        common duplicate; this window is the rare one.
        """
        item.next_attempt_at = utcnow() + dt.timedelta(seconds=seconds)

    def defer(self, item: NotificationOutbox, *, seconds: float) -> None:
        """Wait, because the venue said to.

        Deliberately does not touch ``attempts``. A 429 is an instruction rather
        than a failure, and counting it as one lets a busy minute spend a
        message's five retries and throw away something the owner needed.
        """
        item.status = OutboxStatus.PENDING
        item.next_attempt_at = utcnow() + dt.timedelta(seconds=max(seconds, 0.0))

    def mark_dead(self, item: NotificationOutbox, *, error: str) -> None:
        """Give up now rather than in five minutes' time.

        For failures that retrying cannot fix: the owner blocked the bot, the
        chat is gone, the token was revoked. Four more attempts produce four
        more identical log lines and no message.
        """
        item.status = OutboxStatus.DEAD
        item.attempts += 1
        item.last_error = error[:2000]

    async def mark_sent(self, item: NotificationOutbox) -> None:
        item.status = OutboxStatus.SENT
        item.sent_at = utcnow()
        item.last_error = None

    async def mark_failed(
        self, item: NotificationOutbox, *, error: str, max_attempts: int = 5
    ) -> None:
        """Back off, and give up loudly rather than retrying forever."""
        item.attempts += 1
        item.last_error = error[:2000]
        if item.attempts >= max_attempts:
            item.status = OutboxStatus.DEAD
            return
        item.status = OutboxStatus.FAILED
        backoff = min(2**item.attempts, 300)
        item.next_attempt_at = utcnow() + dt.timedelta(seconds=backoff)


class AuditLogRepository(OwnerScopedRepository):
    model: ClassVar[type[AuditLog]] = AuditLog

    async def record(
        self,
        *,
        actor: AuditActor,
        action: str,
        entity_type: str,
        entity_id: int | None = None,
        actor_owner_id: int | None = None,
        before: dict[str, Any] | None = None,
        after: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> AuditLog:
        entry = AuditLog(
            actor=actor,
            actor_owner_id=actor_owner_id,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            before=before,
            after=after,
            correlation_id=correlation_id,
        )
        return self.add(entry)

    async def for_entity(
        self, *, entity_type: str, entity_id: int, limit: int = 50
    ) -> Sequence[AuditLog]:
        stmt = (
            self.scoped()
            .where(AuditLog.entity_type == entity_type, AuditLog.entity_id == entity_id)
            .order_by(AuditLog.created_at.desc())
            .limit(limit)
        )
        return (await self.session.execute(stmt)).scalars().all()


class IdempotencyRepository(Repository):
    """Replay protection for mutating API calls. Not owner-scoped: the key is
    already unguessable, and scoping it would let one owner's key shadow another's."""

    async def get(self, key: str) -> IdempotencyKey | None:
        return await self.session.get(IdempotencyKey, key)

    async def remember(
        self, *, key: str, endpoint: str, request_hash: str, response: dict[str, Any] | None
    ) -> None:
        await self.session.execute(
            insert(IdempotencyKey)
            .values(key=key, endpoint=endpoint, request_hash=request_hash, response_json=response)
            .on_conflict_do_update(index_elements=["key"], set_={"response_json": response})
        )

    async def replay(self, *, key: str, request_hash: str) -> dict[str, Any] | None:
        """The cached response, if this exact request was already served.

        A key that comes back with a *different* body is a caller bug, not a
        retry, and must be rejected rather than quietly served the old answer.
        """
        existing = await self.get(key)
        if existing is None:
            return None
        if existing.request_hash != request_hash:
            raise ValueError(f"idempotency key {key!r} was reused with a different request body")
        return existing.response_json


__all__ = [
    "AuditLogRepository",
    "DailyStatRepository",
    "IdempotencyRepository",
    "NotificationOutboxRepository",
]
