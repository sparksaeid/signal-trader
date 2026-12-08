"""Signal, trade, order and fill repositories."""

from __future__ import annotations

import datetime as dt
from collections.abc import Collection, Sequence
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import aliased

from src.db.models.message import RawMessage
from src.db.models.order import ExchangeOrder, Fill
from src.db.models.signal import ParsedSignal, SignalTarget
from src.db.models.trade import PositionLeg, Trade
from src.db.repositories.base import OwnerScopedRepository, Repository
from src.domain.enums import (
    ACTIVE_TRADE_STATUSES,
    UNSETTLED_ORDER_STATUSES,
    ExitReason,
    Side,
    SignalType,
    TradeStatus,
)


class ParsedSignalRepository(OwnerScopedRepository):
    model: ClassVar[type[ParsedSignal]] = ParsedSignal

    async def get_for_raw_message(self, raw_message_id: int) -> ParsedSignal | None:
        stmt = self.scoped().where(ParsedSignal.raw_message_id == raw_message_id)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def unacted(self, *, since: dt.datetime, limit: int = 20) -> Sequence[ParsedSignal]:
        """Open signals that have produced no trade on any account.

        The execution worker's poll, and the reason it survives a restart: the
        queue that normally carries a signal from the parser to the executor
        lives in memory, and a process that dies between the two would lose it.

        Bounded by ``since`` rather than swept from the beginning of time. A
        signal nothing routed -- a channel pointed at an account that no longer
        exists -- never produces a row, so without a window it would be
        retried on every poll for ever. Past the window the freshness gate
        would refuse it anyway, and refusing it *would* write a row, which is
        how a signal that is merely stale settles after one attempt.
        """
        traded = select(Trade.parsed_signal_id).where(Trade.parsed_signal_id.is_not(None))
        stmt = (
            self.scoped()
            .where(
                ParsedSignal.signal_type == SignalType.OPEN,
                ParsedSignal.symbol_canonical.is_not(None),
                ParsedSignal.side.is_not(None),
                # A parse the validator refused is not a signal to act on. The
                # queue path only ever handed over complete parses, and this
                # poll -- two seconds behind it -- took the refused ones as
                # well: a "BTW long 10X" heads-up with no stop was traded on
                # 2026-09-15 with a stop invented from the profile's 2%, and the
                # channel's full signal two minutes later was then refused as
                # "a position is already open" -- its real stop never used.
                ParsedSignal.reject_reason.is_(None),
                # An edit that was applied to the trade its earlier revision
                # opened, or deliberately left alone, is settled.
                or_(
                    ParsedSignal.route_denial_code.is_(None),
                    ParsedSignal.route_denial_code.not_in(("edit_applied", "edit_ignored")),
                ),
                ParsedSignal.created_at >= since,
                ParsedSignal.id.not_in(traded),
            )
            .order_by(ParsedSignal.created_at)
            .limit(limit)
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def page(
        self,
        *,
        channel_id: int | None = None,
        symbol: str | None = None,
        limit: int = 50,
        cursor: int | None = None,
        kind: str = "all",
    ) -> Sequence[ParsedSignal]:
        """One page of parsed signals, newest first.

        ``channel_id`` filters through the raw message, which is where the
        channel actually lives -- a parsed signal knows what it says, not where
        it came from.

        ``kind`` is what the list is *of*:

        * ``signals`` -- messages the model read as a new position and the
          validator accepted, **one card per Telegram message**: the newest
          complete revision stands for the post. The tab showed every parse of
          every post that looked like a signal, edits included, and the client
          asked for signals only (2026-09-16);
        * ``incomplete`` -- a new position the message did not finish (no stop,
          no entry, no coin), for a post that never became complete;
        * ``all`` -- every parse, as before.
        """
        stmt = self.scoped().join(RawMessage, RawMessage.id == ParsedSignal.raw_message_id)
        if channel_id is not None:
            stmt = stmt.where(RawMessage.channel_id == channel_id)
        if symbol is not None:
            stmt = stmt.where(ParsedSignal.symbol_canonical == symbol)
        if kind in ("signals", "incomplete"):
            later_raw = aliased(RawMessage)
            later = aliased(ParsedSignal)
            same_post = (
                select(later.id)
                .join(later_raw, later_raw.id == later.raw_message_id)
                .where(
                    later_raw.tg_chat_id == RawMessage.tg_chat_id,
                    later_raw.tg_message_id == RawMessage.tg_message_id,
                    later.signal_type == SignalType.OPEN,
                )
            )
            complete = same_post.where(later.reject_reason.is_(None))
            stmt = stmt.where(ParsedSignal.signal_type == SignalType.OPEN)
            if kind == "signals":
                stmt = stmt.where(
                    ParsedSignal.reject_reason.is_(None),
                    ~complete.where(later_raw.edit_revision > RawMessage.edit_revision).exists(),
                )
            else:
                stmt = stmt.where(
                    ParsedSignal.reject_reason.is_not(None),
                    ~complete.exists(),
                    ~same_post.where(later_raw.edit_revision > RawMessage.edit_revision).exists(),
                )
        if cursor is not None:
            stmt = stmt.where(ParsedSignal.id < cursor)
        return (
            (await self.session.execute(stmt.order_by(ParsedSignal.id.desc()).limit(limit)))
            .scalars()
            .all()
        )

    async def ids_by_post(
        self, posts: Collection[tuple[int, int]]
    ) -> dict[tuple[int, int], list[int]]:
        """Every parse id of every revision of these posts, keyed by (chat, message)."""
        wanted = set(posts)
        if not wanted:
            return {}
        stmt = (
            self.scoped_on(
                ParsedSignal, ParsedSignal.id, RawMessage.tg_chat_id, RawMessage.tg_message_id
            )
            .select_from(ParsedSignal)
            .join(RawMessage, RawMessage.id == ParsedSignal.raw_message_id)
            .where(RawMessage.tg_message_id.in_({message for _, message in wanted}))
        )
        found: dict[tuple[int, int], list[int]] = {}
        for signal_id, chat_id, message_id in (await self.session.execute(stmt)).all():
            key = (int(chat_id), int(message_id))
            if key in wanted:
                found.setdefault(key, []).append(int(signal_id))
        return found

    async def parses_of_message(
        self, *, tg_chat_id: int, tg_message_id: int
    ) -> Sequence[ParsedSignal]:
        """Every parse of every revision of one Telegram message, oldest revision first."""
        stmt = (
            self.scoped()
            .join(RawMessage, RawMessage.id == ParsedSignal.raw_message_id)
            .where(
                RawMessage.tg_chat_id == tg_chat_id,
                RawMessage.tg_message_id == tg_message_id,
            )
            .order_by(RawMessage.edit_revision)
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def targets(self, parsed_signal_id: int) -> Sequence[SignalTarget]:
        stmt = (
            select(SignalTarget)
            .where(SignalTarget.parsed_signal_id == parsed_signal_id)
            .order_by(SignalTarget.kind, SignalTarget.seq)
        )
        return (await self.session.execute(stmt)).scalars().all()


def _not_this_signal(signal_id: int):
    """Exclude one signal's own rows, keeping the NULL-signal (manual) rows.

    ``parsed_signal_id != x`` would silently drop manual trades -- SQL NULL
    fails any comparison -- and a manual position is exposure the caps must
    still see.
    """
    return or_(Trade.parsed_signal_id.is_(None), Trade.parsed_signal_id != signal_id)


class TradeRepository(OwnerScopedRepository):
    model: ClassVar[type[Trade]] = Trade

    async def get_active(self) -> Sequence[Trade]:
        stmt = self.scoped().where(Trade.status.in_(ACTIVE_TRADE_STATUSES))
        return (await self.session.execute(stmt)).scalars().all()

    async def by_position_ticket(self, exchange_account_id: int, position_id: str) -> Trade | None:
        """The trade that opened this venue position, oldest first.

        The ticket is unique per position, but a bug can leave two rows carrying
        it -- the reconciler adopted a remainder it had just closed as trade 46
        beside trade 45 (2026-12-08). The oldest row is the one that opened the
        position, so that is the one a deal is priced against.
        """
        stmt = (
            self.scoped()
            .where(
                Trade.exchange_account_id == exchange_account_id,
                Trade.exchange_position_id == position_id,
            )
            .order_by(Trade.id)
        )
        return (await self.session.execute(stmt)).scalars().first()

    async def position_tickets(self, exchange_account_id: int) -> set[str]:
        """Tickets this account has ever claimed, closed trades included.

        A close is not instantaneous: the request writes the row, the venue
        fills it a moment later, and a sweep in between still sees the position.
        Without the closed rows the reconciler adopted that remainder as a new
        trade with the same ticket, then closed it as "reconciled" with a zero
        P&L (trade 46 after trade 45, 2026-12-08).
        """
        stmt = self.scoped(Trade.exchange_position_id).where(
            Trade.exchange_account_id == exchange_account_id,
            Trade.exchange_position_id.is_not(None),
        )
        rows = (await self.session.execute(stmt)).all()
        return {str(row[0]) for row in rows}

    async def page(
        self,
        *,
        statuses: Collection[TradeStatus] | None = None,
        exchange_account_id: int | None = None,
        symbol: str | None = None,
        updated_since: dt.datetime | None = None,
        limit: int = 50,
        cursor: int | None = None,
    ) -> Sequence[Trade]:
        """One page of trades, newest first.

        **Keyset, not offset.** This list is a live feed -- trades open and
        change status while somebody is scrolling it -- and under a feed an
        offset silently repeats or skips rows as the window shifts beneath it.
        The cursor is the last id seen, and ``id < cursor`` stays correct however
        much arrives in between.

        ``updated_since`` is the WebSocket's gap filler: after a dropped
        connection the client asks for whatever changed while it was away rather
        than refetching everything.
        """
        stmt = self.scoped()
        if statuses:
            stmt = stmt.where(Trade.status.in_(list(statuses)))
        if exchange_account_id is not None:
            stmt = stmt.where(Trade.exchange_account_id == exchange_account_id)
        if symbol is not None:
            stmt = stmt.where(Trade.symbol == symbol)
        if updated_since is not None:
            stmt = stmt.where(Trade.updated_at >= updated_since)
        if cursor is not None:
            stmt = stmt.where(Trade.id < cursor)
        stmt = stmt.order_by(Trade.id.desc()).limit(limit)
        return (await self.session.execute(stmt)).scalars().all()

    async def closed_between(
        self, *, exchange_account_id: int, start: dt.datetime, end: dt.datetime
    ) -> Sequence[Trade]:
        """Trades of one account that closed in ``[start, end)``: one day's exits."""
        stmt = self.scoped().where(
            Trade.exchange_account_id == exchange_account_id,
            Trade.status == TradeStatus.CLOSED,
            Trade.closed_at >= start,
            Trade.closed_at < end,
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def last_reconciled_close(
        self, *, exchange_account_id: int, symbol: str, side: Side, since: dt.datetime
    ) -> Trade | None:
        """The latest trade on this slot the reconciler closed as vanished, since ``since``."""
        stmt = (
            self.scoped()
            .where(
                Trade.exchange_account_id == exchange_account_id,
                Trade.symbol == symbol,
                Trade.side == side,
                Trade.status == TradeStatus.CLOSED,
                Trade.exit_reason == ExitReason.RECONCILED,
                Trade.closed_at >= since,
            )
            .order_by(Trade.closed_at.desc())
            .limit(1)
        )
        return (await self.session.execute(stmt)).scalars().first()

    async def get_active_for_account(self, exchange_account_id: int) -> Sequence[Trade]:
        stmt = self.scoped().where(
            Trade.exchange_account_id == exchange_account_id,
            Trade.status.in_(ACTIVE_TRADE_STATUSES),
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def for_signals(self, parsed_signal_ids: Collection[int]) -> Sequence[Trade]:
        """Every trade produced by any of these signals, in one query.

        The signals tab needs the per-account outcome of fifty signals to draw
        fifty cards. Asking per signal is fifty round trips; asking with an
        ``IN`` is one.
        """
        ids = list(parsed_signal_ids)
        if not ids:
            return []
        stmt = self.scoped().where(Trade.parsed_signal_id.in_(ids))
        return (await self.session.execute(stmt)).scalars().all()

    async def count_active_for_account(
        self, exchange_account_id: int, *, except_signal_id: int | None = None
    ) -> int:
        """The max-positions count.

        Correct only when read inside the transaction that already holds the
        ``daily_stat`` lock -- otherwise it is a snapshot two callers can share.
        The partial unique index on ``trade`` is the backstop for when it is not.

        ``except_signal_id`` leaves out the sibling rungs of one tiered signal:
        the gates judge the signal, and its own rungs are not competing ideas.
        """
        stmt = (
            self.scoped(func.count())
            .select_from(Trade)
            .where(
                Trade.exchange_account_id == exchange_account_id,
                Trade.status.in_(ACTIVE_TRADE_STATUSES),
            )
        )
        if except_signal_id is not None:
            stmt = stmt.where(_not_this_signal(except_signal_id))
        return (await self.session.execute(stmt)).scalar_one()

    async def count_active_for_symbol(
        self, *, exchange_account_id: int, symbol: str, except_signal_id: int | None = None
    ) -> int:
        """The per-symbol cap's count.

        Separate from :meth:`find_open_slot`, which asks about one *side*. In
        hedge mode a long and a short on the same symbol are two positions and
        two slots, but they are two against the per-symbol limit.

        The count is of *signals holding positions*, not of rows: the sibling
        rungs of one tiered signal are one idea and count once, which is what
        ``except_signal_id`` arranges.
        """
        stmt = (
            self.scoped(func.count())
            .select_from(Trade)
            .where(
                Trade.exchange_account_id == exchange_account_id,
                Trade.symbol == symbol,
                Trade.status.in_(ACTIVE_TRADE_STATUSES),
            )
        )
        if except_signal_id is not None:
            stmt = stmt.where(_not_this_signal(except_signal_id))
        return (await self.session.execute(stmt)).scalar_one()

    async def open_notional_usd(self, *, exchange_account_id: int | None = None) -> Decimal:
        """Notional currently committed. Portfolio-wide unless an account is named.

        ``COALESCE`` because ``SUM`` over no rows is NULL, and a NULL reaching
        the gate would compare as an error rather than as zero exposure --
        fail-closed in the least useful direction, denying the very first trade
        of the day.
        """
        stmt = self.scoped(func.coalesce(func.sum(Trade.planned_notional_usd), 0)).where(
            Trade.status.in_(ACTIVE_TRADE_STATUSES)
        )
        if exchange_account_id is not None:
            stmt = stmt.where(Trade.exchange_account_id == exchange_account_id)
        return Decimal((await self.session.execute(stmt)).scalar_one())

    async def last_opened_at_for_symbol(
        self, *, exchange_account_id: int, symbol: str, except_signal_id: int | None = None
    ) -> dt.datetime | None:
        """When this account last *took* a trade on this symbol -- the cooldown clock.

        Measured from ``created_at`` rather than ``opened_at``: a cooldown exists
        to stop a channel re-posting one idea into three positions, and a resting
        entry that has not filled yet is still an idea already acted on.

        ``except_signal_id`` keeps the signal's own earlier rungs from tripping
        the cooldown on their siblings -- a ladder placed in one pass is one
        decision, not a repost.
        """
        stmt = (
            self.scoped(func.max(Trade.created_at))
            .where(
                Trade.exchange_account_id == exchange_account_id,
                Trade.symbol == symbol,
                Trade.status.not_in([TradeStatus.DENIED, TradeStatus.DRAFT]),
            )
            .select_from(Trade)
        )
        if except_signal_id is not None:
            stmt = stmt.where(_not_this_signal(except_signal_id))
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def for_signal(
        self, *, parsed_signal_id: int, exchange_account_id: int, entry_seq: int = 1
    ) -> Trade | None:
        """The trade this signal's rung already produced on this account, if any.

        The unique constraint guarantees there is at most one per rung. Asking
        first turns a redelivered signal into a clean "already traded" rather
        than an ``IntegrityError`` on commit. A tiered signal produces one trade
        per rung, so the caller passes which rung it is deciding.
        """
        stmt = self.scoped().where(
            Trade.parsed_signal_id == parsed_signal_id,
            Trade.exchange_account_id == exchange_account_id,
            Trade.entry_seq == entry_seq,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def find_open_slot(
        self,
        *,
        exchange_account_id: int,
        symbol: str,
        side: Side,
        except_signal_id: int | None = None,
    ) -> Trade | None:
        """The trade currently holding this account/symbol/side slot, if any.

        ``except_signal_id`` removes the sibling rungs of one signal from the
        count: a tiered signal is one trade per rung, and the exposure gates
        judge the *signal*, so its own earlier rungs must not make the next one
        look like a second idea on the same slot.
        """
        stmt = self.scoped().where(
            Trade.exchange_account_id == exchange_account_id,
            Trade.symbol == symbol,
            Trade.side == side,
            Trade.status.in_(ACTIVE_TRADE_STATUSES),
        )
        if except_signal_id is not None:
            stmt = stmt.where(
                or_(
                    Trade.parsed_signal_id.is_(None),
                    Trade.parsed_signal_id != except_signal_id,
                )
            )
        return (await self.session.execute(stmt)).scalars().first()

    async def unprotected(self, *, older_than: dt.datetime) -> Sequence[Trade]:
        """Trades holding a position with no confirmed stop.

        The watchdog's query, backed by a partial index so it stays cheap at 1 Hz.
        Anything here is either about to be protected or about to be closed.
        """
        stmt = self.scoped().where(
            Trade.status.in_([TradeStatus.OPEN, TradeStatus.SCALING_OUT]),
            Trade.sl_confirmed.is_(False),
            Trade.opened_at < older_than,
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def expiring(self, *, now: dt.datetime) -> Sequence[Trade]:
        """Trades past their deadline that still hold a slot.

        Not restricted to ``pending``: an entry order that has been accepted and
        is resting leaves the trade at ``opening``, which is the state a limit
        entry spends its whole life in. Filtering on ``pending`` alone meant the
        sweep never saw the one case it exists for.

        Nor restricted to trades with nothing filled. A laddered entry can have
        one leg filled and another still resting past the deadline; the resting
        leg should be abandoned and the position kept. Whether there is anything
        to cancel is decided per trade by the caller, which is cheaper than
        encoding it here and is the only place that knows.
        """
        stmt = self.scoped().where(
            Trade.status.in_(ACTIVE_TRADE_STATUSES),
            Trade.expires_at.is_not(None),
            Trade.expires_at <= now,
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def legs_for(self, trade_ids: Collection[int]) -> dict[int, list[PositionLeg]]:
        """Every leg of every one of these trades, in one query.

        The positions list draws a ladder on each card, so it needs the legs of
        fifty trades to render fifty cards. Asking per trade is fifty round
        trips -- which the list handler was doing, in a loop, directly under a
        docstring claiming it did not.
        """
        ids = list(trade_ids)
        if not ids:
            return {}
        stmt = (
            select(PositionLeg)
            .where(PositionLeg.trade_id.in_(ids))
            .order_by(PositionLeg.trade_id, PositionLeg.kind, PositionLeg.leg_index)
        )
        found: dict[int, list[PositionLeg]] = {}
        for leg in (await self.session.execute(stmt)).scalars().all():
            found.setdefault(int(leg.trade_id), []).append(leg)
        return found

    async def legs(self, trade_id: int) -> Sequence[PositionLeg]:
        stmt = (
            select(PositionLeg)
            .where(PositionLeg.trade_id == trade_id)
            .order_by(PositionLeg.kind, PositionLeg.leg_index)
        )
        return (await self.session.execute(stmt)).scalars().all()


class ExchangeOrderRepository(OwnerScopedRepository):
    model: ClassVar[type[ExchangeOrder]] = ExchangeOrder

    async def get_by_client_id(
        self, *, exchange_account_id: int, client_order_id: str
    ) -> ExchangeOrder | None:
        """The lookup that resolves an ambiguous timeout.

        The client order id exists in this table before the request is sent, so
        "did that order land" is always answerable.
        """
        stmt = self.scoped().where(
            ExchangeOrder.exchange_account_id == exchange_account_id,
            ExchangeOrder.client_order_id == client_order_id,
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def unsettled(self, *, exchange_account_id: int | None = None) -> Sequence[ExchangeOrder]:
        """The reconciler's work queue."""
        stmt = self.scoped().where(ExchangeOrder.status.in_(UNSETTLED_ORDER_STATUSES))
        if exchange_account_id is not None:
            stmt = stmt.where(ExchangeOrder.exchange_account_id == exchange_account_id)
        return (await self.session.execute(stmt)).scalars().all()

    async def by_exchange_ids(
        self, *, exchange_account_id: int, exchange_order_ids: Collection[str]
    ) -> Sequence[ExchangeOrder]:
        """The rows, on any trade, that carry these venue order ids."""
        ids = list(exchange_order_ids)
        if not ids:
            return []
        stmt = self.scoped().where(
            ExchangeOrder.exchange_account_id == exchange_account_id,
            ExchangeOrder.exchange_order_id.in_(ids),
        )
        return (await self.session.execute(stmt)).scalars().all()

    async def for_trade(self, trade_id: int) -> Sequence[ExchangeOrder]:
        stmt = self.scoped().where(ExchangeOrder.trade_id == trade_id)
        return (await self.session.execute(stmt)).scalars().all()


class FillRepository(OwnerScopedRepository):
    model: ClassVar[type[Fill]] = Fill

    async def ingest(self, **values: Any) -> Fill | None:
        """Record a fill, ignoring one we already have.

        Fills arrive over the WebSocket *and* over REST reconciliation, routinely
        twice. The unique constraint plus ``DO NOTHING`` makes that a no-op, so no
        caller has to remember to deduplicate. ``None`` means "already known".
        """
        stmt = (
            insert(Fill)
            .values(owner_id=self.owner_id, **values)
            .on_conflict_do_nothing(index_elements=["exchange_account_id", "exchange_trade_id"])
            .returning(Fill)
        )
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def for_trade(self, trade_id: int) -> Sequence[Fill]:
        stmt = self.scoped().where(Fill.trade_id == trade_id).order_by(Fill.traded_at)
        return (await self.session.execute(stmt)).scalars().all()


class SignalTargetRepository(Repository):
    """Targets hang off a signal and are never queried on their own, so this is
    unscoped by design -- reaching one requires already holding its parent."""

    async def for_signals(self, parsed_signal_ids: Collection[int]) -> Sequence[SignalTarget]:
        """Every target of any of these signals, in one query. See the note on
        ``TradeRepository.for_signals``."""
        ids = list(parsed_signal_ids)
        if not ids:
            return []
        stmt = select(SignalTarget).where(SignalTarget.parsed_signal_id.in_(ids))
        return (await self.session.execute(stmt)).scalars().all()

    async def add_all(self, targets: Sequence[SignalTarget]) -> None:
        self.session.add_all(list(targets))
