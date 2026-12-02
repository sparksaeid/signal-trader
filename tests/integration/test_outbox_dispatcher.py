"""The outbox, drained.

Everything phase 5 wrote is only worth writing if something delivers it, and
delivery is where the interesting failures live: the same message twice, a
message given up on too early, a message given up on too late, a message for a
transport that does not exist yet. Each of those has a test here, driven through
the real dispatcher against a real database with a transport that records rather
than sends.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import pytest
import pytest_asyncio
from sqlalchemy import update

from src.db.models.ops import NotificationOutbox
from src.domain.enums import (
    Language,
    NotificationKind,
    NotificationTransport,
    OutboxStatus,
)
from src.notifications.dispatcher import OutboxDispatcher
from src.notifications.render import Renderer
from src.notifications.transport import RecordingTransport, TransportError
from tests.support.notifications import SAMPLE_PAYLOADS

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def renderer() -> Renderer:
    return Renderer.load()


@pytest.fixture
def transport() -> RecordingTransport:
    return RecordingTransport()


@pytest.fixture
def dispatcher(uow_factory, renderer, transport) -> OutboxDispatcher:
    return OutboxDispatcher(
        uow_factory,
        renderer,
        {NotificationTransport.TELEGRAM: transport},
        # No pacing in tests: the limiter is Telegram's rule, not ours, and a
        # test that waited for it would be testing aiolimiter.
        rate_per_minute=100_000,
    )


@pytest_asyncio.fixture
async def queue(uow_factory):
    """Puts a real notification in the outbox and hands back its id."""

    async def _queue(
        kind: NotificationKind = NotificationKind.TP_HIT,
        *,
        payload: dict | None = None,
        dedupe_key: str | None = None,
        transport: NotificationTransport = NotificationTransport.TELEGRAM,
    ) -> int | None:
        async with uow_factory() as uow:
            row = await uow.outbox.enqueue(
                kind=kind,
                payload=payload if payload is not None else SAMPLE_PAYLOADS[kind],
                transport=transport,
                dedupe_key=dedupe_key,
            )
            return int(row.id) if row is not None else None

    return _queue


async def _make_due(uow_factory, outbox_id: int) -> None:
    """Bring a backed-off row forward, so a retry can be tested without waiting."""
    async with uow_factory() as uow:
        await uow.session.execute(
            update(NotificationOutbox)
            .where(NotificationOutbox.id == outbox_id)
            .values(next_attempt_at=dt.datetime.now(dt.UTC) - dt.timedelta(seconds=1))
        )


@dataclass(frozen=True, slots=True)
class Row:
    """What the outbox row says, as values.

    A plain object rather than the row itself, for the same reason the
    production code does it: an ORM instance read in one transaction cannot be
    asked anything after that transaction closes, and a test that tried would
    fail with a detachment error instead of the assertion it meant to make.
    """

    status: OutboxStatus
    attempts: int
    sent_at: dt.datetime | None
    next_attempt_at: dt.datetime
    last_error: str | None


async def _read(uow_factory, outbox_id: int) -> Row:
    async with uow_factory.read_only() as uow:
        row = await uow.outbox.get(outbox_id)
        assert row is not None
        return Row(
            status=row.status,
            attempts=row.attempts,
            sent_at=row.sent_at,
            next_attempt_at=row.next_attempt_at,
            last_error=row.last_error,
        )


class TestDelivery:
    async def test_a_queued_notification_reaches_the_owner(
        self, dispatcher, transport, queue, uow_factory
    ) -> None:
        outbox_id = await queue(NotificationKind.TP_HIT)

        assert await dispatcher.drain_once() == 1

        assert transport.kinds == [NotificationKind.TP_HIT]
        assert "BTC/USDT:USDT" in transport.texts[0]
        row = await _read(uow_factory, outbox_id)
        assert row.status is OutboxStatus.SENT
        assert row.sent_at is not None

    async def test_an_empty_outbox_is_not_a_failure(self, dispatcher) -> None:
        assert await dispatcher.drain_once() == 0

    async def test_the_message_is_written_in_the_owners_language(
        self, dispatcher, transport, queue, owner, session
    ) -> None:
        owner.language = Language.EN
        await session.flush()

        await queue(NotificationKind.TP_HIT)
        await dispatcher.drain_once()

        assert "Target 1 hit" in transport.texts[0]

    async def test_a_whole_batch_goes_out_in_one_pass(self, dispatcher, transport, queue) -> None:
        for index in range(5):
            await queue(
                NotificationKind.TP_HIT,
                payload={**SAMPLE_PAYLOADS[NotificationKind.TP_HIT], "tp_index": index + 1},
            )

        assert await dispatcher.drain_once() == 5
        assert len(transport.sent) == 5

    async def test_drain_empties_the_queue_and_stops(self, dispatcher, transport, queue) -> None:
        for index in range(3):
            await queue(
                NotificationKind.TP_HIT,
                payload={**SAMPLE_PAYLOADS[NotificationKind.TP_HIT], "tp_index": index + 1},
            )

        assert await dispatcher.drain(deadline_seconds=5.0) == 3
        assert await dispatcher.drain(deadline_seconds=5.0) == 0


class TestTheOwnersPhoneIsNotAtLeastOnce:
    async def test_the_same_event_queued_twice_is_delivered_once(
        self, dispatcher, transport, queue
    ) -> None:
        """A fill arrives from the stream, the REST check and the reconciler."""
        first = await queue(NotificationKind.TP_HIT, dedupe_key="tp_hit:42:1")
        second = await queue(NotificationKind.TP_HIT, dedupe_key="tp_hit:42:1")

        assert first is not None
        assert second is None  # the partial unique index refused the duplicate

        assert await dispatcher.drain_once() == 1
        assert len(transport.sent) == 1

    async def test_a_leased_row_is_not_sent_again_by_the_next_pass(
        self, dispatcher, transport, queue, uow_factory
    ) -> None:
        """The window between "sent" and "recorded" is what the lease covers."""
        outbox_id = await queue(NotificationKind.TP_HIT)
        await dispatcher.drain_once()

        # Put the row back to pending, as a crash between send and record would.
        async with uow_factory() as uow:
            await uow.session.execute(
                update(NotificationOutbox)
                .where(NotificationOutbox.id == outbox_id)
                .values(status=OutboxStatus.PENDING, sent_at=None)
            )

        assert await dispatcher.drain_once() == 0
        assert len(transport.sent) == 1


class TestFailuresAreTriaged:
    async def test_a_transient_failure_backs_off_and_is_retried(
        self, dispatcher, transport, queue, uow_factory
    ) -> None:
        outbox_id = await queue(NotificationKind.SL_HIT)
        transport.fail_with = TransportError("connection reset")

        assert await dispatcher.drain_once() == 0
        row = await _read(uow_factory, outbox_id)
        assert row.status is OutboxStatus.FAILED
        assert row.attempts == 1
        assert row.next_attempt_at > dt.datetime.now(dt.UTC)

        await _make_due(uow_factory, outbox_id)
        assert await dispatcher.drain_once() == 1
        assert (await _read(uow_factory, outbox_id)).status is OutboxStatus.SENT

    async def test_a_message_that_never_sends_is_given_up_on_loudly(
        self, dispatcher, transport, queue, uow_factory
    ) -> None:
        outbox_id = await queue(NotificationKind.SL_HIT)
        transport.always_fail_with = TransportError("telegram is down")

        for _ in range(5):
            await _make_due(uow_factory, outbox_id)
            await dispatcher.drain_once()

        row = await _read(uow_factory, outbox_id)
        assert row.status is OutboxStatus.DEAD
        assert row.attempts == 5
        assert row.last_error == "telegram is down"

    async def test_a_rate_limit_is_an_instruction_not_a_failure(
        self, dispatcher, transport, queue, uow_factory
    ) -> None:
        """Counting a 429 as a failure lets a busy minute throw a message away."""
        outbox_id = await queue(NotificationKind.TP_HIT)
        transport.fail_with = TransportError("slow down", retry_after=12)

        assert await dispatcher.drain_once() == 0

        row = await _read(uow_factory, outbox_id)
        assert row.attempts == 0
        assert row.status is OutboxStatus.PENDING
        assert row.next_attempt_at > dt.datetime.now(dt.UTC) + dt.timedelta(seconds=10)

    async def test_a_permanent_failure_is_not_retried_at_all(
        self, dispatcher, transport, queue, uow_factory
    ) -> None:
        """The owner blocked the bot. Four more attempts change nothing."""
        outbox_id = await queue(NotificationKind.TP_HIT)
        transport.always_fail_with = TransportError("bot was blocked by the user", permanent=True)

        assert await dispatcher.drain_once() == 0

        row = await _read(uow_factory, outbox_id)
        assert row.status is OutboxStatus.DEAD
        assert row.attempts == 1

    async def test_an_unexpected_exception_is_treated_as_transient(
        self, dispatcher, transport, queue, uow_factory
    ) -> None:
        """A bug in a transport must not be permanent for the owner's messages."""
        outbox_id = await queue(NotificationKind.TP_HIT)
        transport.always_fail_with = RuntimeError("something nobody translated")  # type: ignore[assignment]

        assert await dispatcher.drain_once() == 0
        assert (await _read(uow_factory, outbox_id)).status is OutboxStatus.FAILED


class TestTransportsItCannotServe:
    async def test_a_websocket_row_is_left_for_the_transport_that_will_exist(
        self, dispatcher, transport, queue, uow_factory
    ) -> None:
        """Phase 7 adds the websocket transport, and the backlog is still there."""
        outbox_id = await queue(NotificationKind.TP_HIT, transport=NotificationTransport.WEBSOCKET)

        assert await dispatcher.drain_once() == 0
        assert transport.sent == []

        row = await _read(uow_factory, outbox_id)
        assert row.status is OutboxStatus.PENDING
        assert row.attempts == 0

    async def test_it_counts_as_pending_until_something_delivers_it(
        self, queue, uow_factory
    ) -> None:
        await queue(NotificationKind.TP_HIT, transport=NotificationTransport.WEBSOCKET)
        async with uow_factory.read_only() as uow:
            assert await uow.outbox.count_pending() == 1
