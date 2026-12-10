"""Channel, routing and raw-message repositories."""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Collection, Sequence
from typing import Any, ClassVar, cast

from sqlalchemy import CursorResult, func, update
from sqlalchemy.dialects.postgresql import insert

from src.db.models.account import ExchangeAccount
from src.db.models.channel import Channel, ChannelAccountRouting
from src.db.models.message import RawMessage
from src.db.models.owner import SystemState
from src.db.models.signal import ParsedSignal
from src.db.repositories.base import OwnerScopedRepository
from src.db.repositories.identity import OwnerDefaultsRepository
from src.domain.enums import Environment, RawMessageStatus
from src.ingestion.identity import bare_chat_id, channel_form
from src.trading.routing import (
    ResolvedRoute,
    RouteDenial,
    resolve_account,
    resolve_mode,
    resolve_route,
)


def text_digest(text: str | None) -> bytes | None:
    """SHA-256 of the message text, used to spot a repost under a new message id."""
    if text is None:
        return None
    return hashlib.sha256(text.strip().encode()).digest()


class ChannelRepository(OwnerScopedRepository):
    model: ClassVar[type[Channel]] = Channel

    async def list_enabled(self) -> Sequence[Channel]:
        stmt = self.scoped().where(Channel.is_enabled.is_(True))
        return (await self.session.execute(stmt)).scalars().all()

    async def activity(self) -> dict[int, tuple[int, int]]:
        """Posts seen and signals recognised, per channel, counted from the rows.

        **The counters were a JSON field nothing ever wrote.** The channel list
        read ``stats.messages_seen`` and ``stats.signals_parsed`` and every
        channel said "0 signals" -- the client's test channel after eight posts
        and seven trades. Counting the rows cannot drift from them.

        A post counts once however often it was edited; a signal counts when the
        parse was not refused.
        """
        seen = (
            self.scoped_on(RawMessage, RawMessage.channel_id, func.count(RawMessage.id))
            .where(RawMessage.edit_revision == 0)
            .group_by(RawMessage.channel_id)
        )
        recognised = (
            self.scoped_on(ParsedSignal, RawMessage.channel_id, func.count(ParsedSignal.id))
            .select_from(ParsedSignal)
            .join(RawMessage, RawMessage.id == ParsedSignal.raw_message_id)
            .where(ParsedSignal.reject_reason.is_(None))
            .group_by(RawMessage.channel_id)
        )
        posts = {int(row[0]): int(row[1]) for row in (await self.session.execute(seen)).all()}
        signals = {
            int(row[0]): int(row[1]) for row in (await self.session.execute(recognised)).all()
        }
        return {
            channel_id: (posts.get(channel_id, 0), signals.get(channel_id, 0))
            for channel_id in posts.keys() | signals.keys()
        }

    async def get_by_tg_chat_id(self, tg_chat_id: int) -> Channel | None:
        """By chat id, in whichever spelling the caller has.

        Telegram names one channel two ways -- ``2221745662`` and
        ``-1002221745662`` -- and :mod:`src.ingestion.identity` exists because
        comparing the two forms is a silent, total failure. This lookup used to
        match exactly, so a row written in one spelling was invisible to a
        caller holding the other, and "add this channel" then wrote a *second*
        row for the same channel: two rows, two routes, one signal counted and
        traded twice.

        Oldest first, so a database that already has such a pair resolves to
        the original rather than to whichever row the planner happened to
        return.
        """
        bare = bare_chat_id(tg_chat_id)
        spellings = {tg_chat_id, bare, channel_form(bare)}
        stmt = self.scoped().where(Channel.tg_chat_id.in_(spellings)).order_by(Channel.id)
        return (await self.session.execute(stmt)).scalars().first()

    async def watched_chat_ids(self) -> set[int]:
        """The in-memory filter set for the single catch-all Telethon handler.

        One handler filtering on a set beats one handler per channel: adding a
        channel is a set update rather than a full teardown and re-registration,
        which is what made the reference miss signals for up to an hour.
        """
        stmt = self.scoped(Channel.tg_chat_id).where(Channel.is_enabled.is_(True))
        return set((await self.session.execute(stmt)).scalars().all())


class RouteResolver(OwnerScopedRepository):
    """Loads the three levels of the chain and hands them to the pure resolver.

    Split this way on purpose: every rule about precedence lives in
    :mod:`src.trading.routing` as a function over plain values, so it is tested
    without a database, and this class does nothing but fetch. The alternative
    -- resolving inside a query with ``COALESCE`` -- would be one round trip
    shorter and would put the most safety-critical logic in the system somewhere
    it can only be tested against live Postgres.
    """

    model: ClassVar[type[Channel]] = Channel

    async def resolve(self, channel_id: int) -> ResolvedRoute | RouteDenial:
        channel = (
            await self.session.execute(self.scoped().where(Channel.id == channel_id))
        ).scalar_one_or_none()
        if channel is None:
            return RouteDenial("no_channel", f"no channel {channel_id} for this owner")
        if not channel.is_enabled:
            return RouteDenial("channel_disabled", "the channel is switched off")

        defaults = await OwnerDefaultsRepository(self.session).ensure(self.owner_id)

        # The account has to be known before the override can be looked up: the
        # override row is keyed by (channel, account), and resolving the other
        # way round would let a stale row for an account this channel no longer
        # uses decide where the trade goes.
        mode = resolve_mode(channel, defaults)
        account_id = resolve_account(channel, defaults, mode)
        override = None
        if account_id is not None:
            override = (
                await self.session.execute(
                    self.scoped_on(ChannelAccountRouting)
                    .where(
                        ChannelAccountRouting.channel_id == channel_id,
                        ChannelAccountRouting.exchange_account_id == account_id,
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()

        # The owner's arm, read here rather than passed in: `resolve` is the one
        # place that knows a route is being decided, and a caller that had to
        # remember to fetch the flag is a caller that will one day forget.
        flags = await self.session.get(SystemState, 1)
        return resolve_route(
            channel=channel,
            defaults=defaults,
            override=override,
            live_armed=bool(flags is not None and flags.live_trading_armed),
            live_account_ids=await self._live_account_ids(),
        )

    async def _live_account_ids(self) -> set[int]:
        """The owner's accounts that are on a real venue rather than a demo one.

        Fetched on every resolve rather than cached: it is one indexed read of a
        handful of rows on a path that is already several queries deep, and the
        thing it decides is whether real money moves. A cache here would be a
        few microseconds bought against the possibility of an account switched
        to live being treated as demo until something happened to expire it.
        """
        stmt = self.scoped_on(ExchangeAccount, ExchangeAccount.id).where(
            ExchangeAccount.environment == Environment.LIVE
        )
        return set((await self.session.execute(stmt)).scalars().all())


class RoutingRepository(OwnerScopedRepository):
    model: ClassVar[type[ChannelAccountRouting]] = ChannelAccountRouting

    async def for_channel(self, channel_id: int) -> Sequence[ChannelAccountRouting]:
        """The fan-out: every enabled account this channel trades on."""
        stmt = self.scoped().where(
            ChannelAccountRouting.channel_id == channel_id,
            ChannelAccountRouting.is_enabled.is_(True),
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def for_channels(self, channel_ids: Collection[int]) -> Sequence[ChannelAccountRouting]:
        """The routes of a whole page of signals in one query."""
        ids = list(channel_ids)
        if not ids:
            return []
        stmt = self.scoped().where(
            ChannelAccountRouting.channel_id.in_(ids),
            ChannelAccountRouting.is_enabled.is_(True),
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def get_pair(
        self, *, channel_id: int, exchange_account_id: int
    ) -> ChannelAccountRouting | None:
        stmt = self.scoped().where(
            ChannelAccountRouting.channel_id == channel_id,
            ChannelAccountRouting.exchange_account_id == exchange_account_id,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()


class RawMessageRepository(OwnerScopedRepository):
    model: ClassVar[type[RawMessage]] = RawMessage

    async def record(
        self,
        *,
        channel_id: int,
        tg_chat_id: int,
        tg_message_id: int,
        text: str | None,
        posted_at: dt.datetime | None,
        edit_revision: int = 0,
        grouped_id: int | None = None,
        reply_to_message_id: int | None = None,
        has_media: bool = False,
        is_forward: bool = False,
        forward_from: str | None = None,
        status: RawMessageStatus = RawMessageStatus.RECEIVED,
    ) -> RawMessage | None:
        """Persist an inbound message, or return ``None`` if we already have it.

        ``ON CONFLICT DO NOTHING`` against
        ``(tg_chat_id, tg_message_id, edit_revision)``. This one method is why a
        reposted, re-delivered or replayed message cannot become a second live
        trade -- and why the Telethon handler can be careless about at-least-once
        delivery, which is the only kind Telegram offers.

        Returning ``None`` for a duplicate is deliberate: the caller can tell
        "new work" from "already seen" without a second query.
        """
        stmt = (
            insert(RawMessage)
            .values(
                owner_id=self.owner_id,
                channel_id=channel_id,
                tg_chat_id=tg_chat_id,
                tg_message_id=tg_message_id,
                edit_revision=edit_revision,
                grouped_id=grouped_id,
                reply_to_message_id=reply_to_message_id,
                text_body=text,
                text_sha256=text_digest(text),
                has_media=has_media,
                is_forward=is_forward,
                forward_from=forward_from,
                posted_at=posted_at,
                status=status,
            )
            .on_conflict_do_nothing(index_elements=["tg_chat_id", "tg_message_id", "edit_revision"])
            .returning(RawMessage)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def next_edit_revision(self, *, tg_chat_id: int, tg_message_id: int) -> int:
        """The revision number a newly-seen edit of this message should take.

        Telegram gives no revision counter, so it is derived: one more than the
        highest we hold. Two edits arriving at the same instant can compute the
        same number, and the unique constraint then drops the loser -- which is
        the right outcome. Losing a duplicate revision costs nothing; the
        alternative, a sequence that can collide silently, would let one edit
        overwrite another.
        """
        stmt = self.scoped(func.max(RawMessage.edit_revision)).where(
            RawMessage.tg_chat_id == tg_chat_id,
            RawMessage.tg_message_id == tg_message_id,
        )
        highest = (await self.session.execute(stmt)).scalar_one_or_none()
        return (highest or 0) + 1

    async def recent_duplicate(
        self, *, channel_id: int, text: str | None, within: dt.timedelta
    ) -> RawMessage | None:
        """Same text, same channel, recently.

        Catches the case the unique constraint cannot: a channel deleting and
        reposting a signal, which arrives with a brand-new message id.
        """
        digest = text_digest(text)
        if digest is None:
            return None
        cutoff = dt.datetime.now(dt.UTC) - within
        stmt = (
            self.scoped()
            .where(
                RawMessage.channel_id == channel_id,
                RawMessage.text_sha256 == digest,
                RawMessage.received_at >= cutoff,
            )
            .order_by(RawMessage.received_at.desc())
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalars().first()

    async def latest_revision(self, *, tg_chat_id: int, tg_message_id: int) -> RawMessage | None:
        """The newest revision we hold of one Telegram message."""
        stmt = (
            self.scoped()
            .where(
                RawMessage.tg_chat_id == tg_chat_id,
                RawMessage.tg_message_id == tg_message_id,
            )
            .order_by(RawMessage.edit_revision.desc())
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalars().first()

    async def replies_before(
        self, *, tg_chat_id: int, reply_to: int, before_message_id: int, limit: int = 2
    ) -> list[RawMessage]:
        """Earlier replies to the same post, oldest first, newest revision each.

        A channel that posts "SUI | take a short" and then answers it twice --
        "TP : 0.6881", then "SL : 0.7181" -- has told us one signal in three
        posts, and the third can only be read with the other two.
        """
        stmt = (
            self.scoped()
            .where(
                RawMessage.tg_chat_id == tg_chat_id,
                RawMessage.reply_to_message_id == reply_to,
                RawMessage.tg_message_id < before_message_id,
            )
            .order_by(RawMessage.tg_message_id.desc(), RawMessage.edit_revision.desc())
        )
        newest: dict[int, RawMessage] = {}
        for row in (await self.session.execute(stmt)).scalars().all():
            if int(row.tg_message_id) not in newest and len(newest) >= limit:
                break
            newest.setdefault(int(row.tg_message_id), row)
        return sorted(newest.values(), key=lambda row: row.tg_message_id)

    async def earlier_in_channel(
        self, *, channel_id: int, before_message_id: int, since: dt.datetime, limit: int = 3
    ) -> list[RawMessage]:
        """The channel's last few posts before this one, newest first, newest revision each."""
        stmt = (
            self.scoped()
            .where(
                RawMessage.channel_id == channel_id,
                RawMessage.tg_message_id < before_message_id,
                func.coalesce(RawMessage.posted_at, RawMessage.received_at) >= since,
            )
            .order_by(RawMessage.tg_message_id.desc(), RawMessage.edit_revision.desc())
        )
        newest: dict[int, RawMessage] = {}
        for row in (await self.session.execute(stmt)).scalars().all():
            if int(row.tg_message_id) not in newest and len(newest) >= limit:
                break
            newest.setdefault(int(row.tg_message_id), row)
        return sorted(newest.values(), key=lambda row: row.tg_message_id, reverse=True)

    async def claim_one(self, message_id: int) -> bool:
        """Claim one message for parsing. ``True`` if this caller won it.

        A conditional update: ``RECEIVED -> PARSING``, and the row count says
        whether anyone else got there first. The queue path needs this because
        it and the poll path race for the same row -- the listener pushes an id
        onto the queue *and* leaves the row ``received``, so a poll that runs
        before the queue is drained claims it, parses it, and then the queue
        hands it over to be parsed a second time.

        That was happening in production: two ``parse.done`` lines for the same
        ``raw_message_id`` 65 ms apart. It corrupted nothing -- the write
        replaces rather than appends -- but it spent a model call for no reason,
        and "at-least-once delivery is handled by the database" was only true on
        one of the two paths.
        """
        stmt = (
            update(RawMessage)
            .where(
                RawMessage.id == message_id,
                RawMessage.owner_id == self.owner_id,
                RawMessage.status == RawMessageStatus.RECEIVED,
            )
            .values(status=RawMessageStatus.PARSING)
        )
        result = await self.session.execute(stmt)
        # CursorResult carries rowcount; the base Result protocol does not, and
        # an UPDATE always yields the former.
        return bool(cast("CursorResult[Any]", result).rowcount)

    async def requeue_failed(self, *, since: dt.datetime) -> int:
        """Put recent infrastructure failures back in the parse queue.

        ``FAILED`` is reserved for provider outages and unexpected exceptions,
        not for messages the model read and refused. Without this reset a
        transient 503 was permanent: the poller only claims ``RECEIVED``, so a
        complete gold signal that arrived during a model outage never reached
        the executor. ``since`` bounds the retry window so an old message is
        not re-read after its trade window has closed.
        """
        stmt = (
            update(RawMessage)
            .where(
                RawMessage.owner_id == self.owner_id,
                RawMessage.status == RawMessageStatus.FAILED,
                RawMessage.received_at >= since,
            )
            .values(status=RawMessageStatus.RECEIVED)
        )
        result = await self.session.execute(stmt)
        return int(getattr(result, "rowcount", 0) or 0)

    async def claim_pending(self, limit: int = 20) -> Sequence[RawMessage]:
        """Take the next batch of unparsed messages.

        ``FOR UPDATE SKIP LOCKED`` so several parse workers can share the queue
        without stepping on one another.
        """
        stmt = (
            self.scoped()
            .where(RawMessage.status == RawMessageStatus.RECEIVED)
            .order_by(RawMessage.received_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        for row in rows:
            row.status = RawMessageStatus.PARSING
        return rows

    async def by_ids(self, message_ids: Collection[int]) -> Sequence[RawMessage]:
        """Several messages in one query.

        The signals list needs the raw text of every signal on the page. One
        query with an ``IN`` rather than one per row, for the same reason the
        trade and target lookups next to it are batched.
        """
        ids = list(message_ids)
        if not ids:
            return []
        return (
            (await self.session.execute(self.scoped().where(RawMessage.id.in_(ids))))
            .scalars()
            .all()
        )

    async def latest_for_channel(self, channel_id: int, limit: int = 20) -> Sequence[RawMessage]:
        stmt = (
            self.scoped()
            .where(RawMessage.channel_id == channel_id)
            .order_by(RawMessage.received_at.desc())
            .limit(limit)
        )
        return (await self.session.execute(stmt)).scalars().all()


__all__ = [
    "ChannelRepository",
    "RawMessageRepository",
    "RouteResolver",
    "RoutingRepository",
    "text_digest",
]
