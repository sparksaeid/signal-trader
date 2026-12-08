"""Recording messages and persisting parses, against a real database.

The parts that can only be proven here: the unique constraint that makes
at-least-once delivery safe, and the worker writing a signal plus its target
rows in one transaction.

The model is faked. What is under test is the plumbing -- whether a parse
becomes rows, and whether a second parse replaces the first rather than
accumulating beside it. Whether the model reads Persian correctly is measured
against the corpus by ``scripts/parser_report.py``, which is a different
question and needs a different tool.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models.channel import Channel
from src.db.uow import UnitOfWork
from src.domain.enums import ChannelKind, RawMessageStatus, SignalType, TargetKind
from src.parsing.llm.port import LLMResult, LLMUsage
from src.parsing.worker import ParseWorker

pytestmark = pytest.mark.integration

SIGNAL_TEXT = "ACE\nشورت\nمارکت\nاهرم 25\nکراس\n13 درصد از سرمایه \nاستاپ \n0.30\nتیپی\n0.20"
CHAT_ID = 2221745662

PAYLOAD = {
    "is_signal": True,
    "signal_type": "open",
    "symbol": "ACE",
    "side": "short",
    "entries": [],
    "take_profits": ["0.20", "0.17"],
    "stop_loss": "0.30",
    "leverage": 25,
    "confidence": 0.95,
}


class FakeProvider:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls = 0

    @property
    def model(self) -> str:
        return "fake-model"

    async def extract(self, text: str, *, schema: dict, instruction: str) -> LLMResult:
        self.calls += 1
        return LLMResult(
            payload=self.payload,
            usage=LLMUsage(model="fake-model", latency_ms=7, input_tokens=11, output_tokens=3),
        )

    async def aclose(self) -> None:
        return None


class SessionBoundFactory:
    """A ``UnitOfWorkFactory`` that reuses the test's transaction.

    The real factory opens a fresh session per call, which would escape the
    rollback the fixture depends on and leave rows behind.
    """

    def __init__(self, session: AsyncSession, owner_id: int) -> None:
        self._session = session
        self.owner_id = owner_id

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[UnitOfWork]:
        yield UnitOfWork(self._session, self.owner_id)
        await self._session.flush()

    @asynccontextmanager
    async def read_only(self) -> AsyncIterator[UnitOfWork]:
        yield UnitOfWork(self._session, self.owner_id)


@pytest.fixture
async def channel(session: AsyncSession, owner) -> Channel:
    row = Channel(
        owner_id=owner.id,
        tg_chat_id=CHAT_ID,
        title="Crypto Shin",
        username="cryptosdo",
        kind=ChannelKind.CHANNEL,
        is_enabled=True,
    )
    session.add(row)
    await session.flush()
    return row


def factory(session: AsyncSession, owner) -> SessionBoundFactory:
    return SessionBoundFactory(session, owner.id)


class TestRecording:
    async def test_the_same_message_twice_is_recorded_once(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        """The constraint that makes at-least-once delivery safe.

        Telegram offers no other kind, so a reconnect replaying a signal must be
        a no-op rather than a second trade. The handler is allowed to be
        careless precisely because this is not.
        """
        uow = UnitOfWork(session, owner.id)
        first = await uow.messages.record(
            channel_id=channel.id,
            tg_chat_id=CHAT_ID,
            tg_message_id=555,
            text=SIGNAL_TEXT,
            posted_at=dt.datetime.now(dt.UTC),
        )
        second = await uow.messages.record(
            channel_id=channel.id,
            tg_chat_id=CHAT_ID,
            tg_message_id=555,
            text=SIGNAL_TEXT,
            posted_at=dt.datetime.now(dt.UTC),
        )
        assert first is not None
        assert second is None

    async def test_an_edit_is_a_new_row_not_an_update(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        """So the parse history of a corrected signal stays visible."""
        uow = UnitOfWork(session, owner.id)
        original = await uow.messages.record(
            channel_id=channel.id,
            tg_chat_id=CHAT_ID,
            tg_message_id=777,
            text="first version",
            posted_at=dt.datetime.now(dt.UTC),
        )
        revision = await uow.messages.next_edit_revision(tg_chat_id=CHAT_ID, tg_message_id=777)
        edited = await uow.messages.record(
            channel_id=channel.id,
            tg_chat_id=CHAT_ID,
            tg_message_id=777,
            text="corrected version",
            posted_at=dt.datetime.now(dt.UTC),
            edit_revision=revision,
        )
        assert original is not None
        assert edited is not None
        assert revision == 1
        assert edited.id != original.id
        assert edited.text_body == "corrected version"

    async def test_revisions_keep_climbing(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        uow = UnitOfWork(session, owner.id)
        for expected in (0, 1, 2):
            revision = (
                0
                if expected == 0
                else await uow.messages.next_edit_revision(tg_chat_id=CHAT_ID, tg_message_id=888)
            )
            assert revision == expected
            await uow.messages.record(
                channel_id=channel.id,
                tg_chat_id=CHAT_ID,
                tg_message_id=888,
                text=f"v{expected}",
                posted_at=dt.datetime.now(dt.UTC),
                edit_revision=revision,
            )

    async def test_a_stale_message_is_recorded_but_not_queued_for_parsing(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        """The status is the record that it arrived and was skipped."""
        uow = UnitOfWork(session, owner.id)
        row = await uow.messages.record(
            channel_id=channel.id,
            tg_chat_id=CHAT_ID,
            tg_message_id=999,
            text=SIGNAL_TEXT,
            posted_at=dt.datetime.now(dt.UTC) - dt.timedelta(days=1),
            status=RawMessageStatus.IGNORED,
        )
        assert row is not None
        assert row.status is RawMessageStatus.IGNORED

        pending = await uow.messages.claim_pending()
        assert row.id not in [p.id for p in pending]


class TestWorkerPersistence:
    async def _record(self, session: AsyncSession, owner, channel: Channel, message_id: int) -> int:
        uow = UnitOfWork(session, owner.id)
        row = await uow.messages.record(
            channel_id=channel.id,
            tg_chat_id=CHAT_ID,
            tg_message_id=message_id,
            text=SIGNAL_TEXT,
            posted_at=dt.datetime.now(dt.UTC),
        )
        assert row is not None
        await session.flush()
        return int(row.id)

    async def test_a_complete_signal_becomes_a_row_with_its_targets(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        message_id = await self._record(session, owner, channel, 1001)
        provider = FakeProvider(PAYLOAD)
        worker = ParseWorker(factory(session, owner), asyncio.Queue(), provider=provider)

        found = await worker.parse_one(message_id)
        assert found is not None
        assert found.complete

        uow = UnitOfWork(session, owner.id)
        parsed = await uow.signals.get_for_raw_message(message_id)
        assert parsed is not None
        assert parsed.signal_type is SignalType.OPEN
        assert parsed.symbol_raw == "ACE"
        # Canonicalised for the venue, not stored as the channel wrote it.
        assert parsed.symbol_canonical == "ACE/USDT:USDT"
        assert parsed.stop_loss == Decimal("0.30")
        assert parsed.leverage_hint == 25
        assert parsed.llm_model == "fake-model"
        assert parsed.llm_latency_ms == 7

        targets = await uow.signals.targets(parsed.id)
        take_profits = [t for t in targets if t.kind is TargetKind.TP]
        assert [t.price for t in take_profits] == [Decimal("0.20"), Decimal("0.17")]
        assert [t.seq for t in take_profits] == [1, 2]

    async def test_the_raw_message_is_marked_parsed(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        message_id = await self._record(session, owner, channel, 1002)
        worker = ParseWorker(
            factory(session, owner), asyncio.Queue(), provider=FakeProvider(PAYLOAD)
        )
        await worker.parse_one(message_id)

        row = await UnitOfWork(session, owner.id).messages.get(message_id)
        assert row is not None
        assert row.status is RawMessageStatus.PARSED

    async def test_a_non_signal_is_ignored_not_failed(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        """ "Read, and correctly not a signal" must not look like a backlog.

        It is the overwhelming majority of traffic in these channels.
        """
        message_id = await self._record(session, owner, channel, 1003)
        payload = {**PAYLOAD, "is_signal": False, "signal_type": "unknown"}
        worker = ParseWorker(
            factory(session, owner), asyncio.Queue(), provider=FakeProvider(payload)
        )
        await worker.parse_one(message_id)

        row = await UnitOfWork(session, owner.id).messages.get(message_id)
        assert row is not None
        assert row.status is RawMessageStatus.IGNORED

    async def test_a_provider_outage_is_marked_failed_so_it_is_retried(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        """Not the message's fault, so it must not be filed as understood."""
        message_id = await self._record(session, owner, channel, 1004)
        worker = ParseWorker(factory(session, owner), asyncio.Queue(), provider=None)
        await worker.parse_one(message_id)

        row = await UnitOfWork(session, owner.id).messages.get(message_id)
        assert row is not None
        assert row.status is RawMessageStatus.FAILED

    async def test_a_provider_outage_is_requeued_for_a_later_sweep(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        """A 503 is not a permanent verdict, and the poller claims only RECEIVED.

        Without this reset a complete signal that arrived during a model outage
        stayed ``failed`` forever and nothing downstream ever saw it.
        """
        message_id = await self._record(session, owner, channel, 1006)
        worker = ParseWorker(factory(session, owner), asyncio.Queue(), provider=None)
        await worker.parse_one(message_id)

        since = dt.datetime.now(dt.UTC) - dt.timedelta(minutes=5)
        async with factory(session, owner)() as uow:
            assert await uow.messages.requeue_failed(since=since) >= 1

        row = await UnitOfWork(session, owner.id).messages.get(message_id)
        assert row is not None
        assert row.status is RawMessageStatus.RECEIVED

    async def test_re_parsing_replaces_rather_than_accumulates(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        """One parse per message, so "what did we think this said" has one answer.

        And the old take-profit rows must go with it -- a replacement inheriting
        the targets of a previous interpretation is how a signal ends up with
        five rungs it never asked for.
        """
        message_id = await self._record(session, owner, channel, 1005)
        first = ParseWorker(
            factory(session, owner), asyncio.Queue(), provider=FakeProvider(PAYLOAD)
        )
        await first.parse_one(message_id)

        revised = {**PAYLOAD, "take_profits": ["0.19"], "stop_loss": "0.31"}
        second = ParseWorker(
            factory(session, owner), asyncio.Queue(), provider=FakeProvider(revised)
        )
        await second.parse_one(message_id)

        uow = UnitOfWork(session, owner.id)
        parsed = await uow.signals.get_for_raw_message(message_id)
        assert parsed is not None
        assert parsed.stop_loss == Decimal("0.31")
        targets = [t for t in await uow.signals.targets(parsed.id) if t.kind is TargetKind.TP]
        assert [t.price for t in targets] == [Decimal("0.19")]

    async def test_prefiltered_noise_never_calls_the_model(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        uow = UnitOfWork(session, owner.id)
        row = await uow.messages.record(
            channel_id=channel.id,
            tg_chat_id=CHAT_ID,
            tg_message_id=1006,
            text="مرسی استاد دمت گرم",
            posted_at=dt.datetime.now(dt.UTC),
        )
        assert row is not None
        await session.flush()

        provider = FakeProvider(PAYLOAD)
        worker = ParseWorker(factory(session, owner), asyncio.Queue(), provider=provider)
        await worker.parse_one(int(row.id))

        assert provider.calls == 0
        refreshed = await uow.messages.get(int(row.id))
        assert refreshed is not None
        assert refreshed.status is RawMessageStatus.IGNORED

    async def test_a_row_can_only_be_claimed_once(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        """The fix for a real double-parse seen in production.

        The listener pushes an id onto the queue *and* leaves the row
        ``received``, so a poll running before the queue drains claims it,
        parses it, and then the queue offers it again. Two ``parse.done`` lines
        for one message, 65 ms apart, and two model calls for one signal.

        Nothing was corrupted -- the write replaces rather than appends -- but
        the claim is what makes "handled by the database, not by care" true on
        both paths rather than one.
        """
        message_id = await self._record(session, owner, channel, 1007)
        uow = UnitOfWork(session, owner.id)

        assert await uow.messages.claim_one(message_id) is True
        assert await uow.messages.claim_one(message_id) is False

    async def test_claiming_a_row_the_poll_already_took_fails(
        self, session: AsyncSession, owner, channel: Channel
    ) -> None:
        message_id = await self._record(session, owner, channel, 1008)
        uow = UnitOfWork(session, owner.id)

        claimed = await uow.messages.claim_pending()
        assert message_id in [row.id for row in claimed]
        await session.flush()

        # The queue path must now decline it rather than parse it again.
        assert await uow.messages.claim_one(message_id) is False

    async def test_claiming_a_nonexistent_row_is_false_not_an_error(
        self, session: AsyncSession, owner
    ) -> None:
        uow = UnitOfWork(session, owner.id)
        assert await uow.messages.claim_one(10_000_001) is False

    async def test_a_missing_message_is_not_an_error(self, session: AsyncSession, owner) -> None:
        worker = ParseWorker(
            factory(session, owner), asyncio.Queue(), provider=FakeProvider(PAYLOAD)
        )
        assert await worker.parse_one(10_000_000) is None
