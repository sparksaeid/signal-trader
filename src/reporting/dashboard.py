"""The dashboard's window: what the signals came to, day by day, and the balance.

Three answers the client asked for on 2026-09-16, each defined here once so the
screen does no arithmetic of its own:

**The signal tally adds up.** "Signals" on the dashboard is the set whose
outcome is already known: a **win** (its closed trades made money after fees),
a **loss** (they did not), or **rejected** (it never became a position --
refused by a rule, routed nowhere, cancelled or expired before filling).
Open/waiting positions are reported separately. So the client's explicit
invariant is always true: ``signals = wins + losses + rejected``. The dashboard used to count wins
and losses as target and stop *hits* from the accounts' day rows and signals
from the first page of the signals list, and the four numbers did not add up
to anything.

**Days are the owner's days.** A result belongs to the local date its trade
closed on, and every day of the window is present, so a quiet day is a zero bar
rather than a missing one.

**The balance is the venue's.** Sampled from ``balance_snapshot``, the last
sample in each slice of the window, summed across accounts -- the same number
the dashboard's headline shows, over time.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import func

from src.db.models.account import BalanceSnapshot
from src.db.models.message import RawMessage
from src.db.models.signal import ParsedSignal
from src.db.models.trade import Trade
from src.db.uow import UnitOfWork
from src.domain.enums import ACTIVE_TRADE_STATUSES, SignalType, TradeStatus
from src.domain.money import ZERO

#: How many points a balance line is drawn with, whatever the window.
BALANCE_POINTS = 60


@dataclass(frozen=True, slots=True)
class SignalTally:
    signals: int = 0
    wins: int = 0
    losses: int = 0
    rejected: int = 0
    open: int = 0


@dataclass(frozen=True, slots=True)
class DayResult:
    day: dt.date
    net: Decimal
    trades: int
    wins: int


@dataclass(frozen=True, slots=True)
class BalancePoint:
    at: dt.datetime
    total: Decimal


async def signal_tally(uow: UnitOfWork, *, since: dt.datetime, until: dt.datetime) -> SignalTally:
    """Every accepted signal posted in the window, and what became of it."""
    posted = func.coalesce(RawMessage.posted_at, RawMessage.received_at)
    stmt = (
        uow.signals.scoped_on(
            ParsedSignal, ParsedSignal.id, RawMessage.tg_chat_id, RawMessage.tg_message_id
        )
        .select_from(ParsedSignal)
        .join(RawMessage, RawMessage.id == ParsedSignal.raw_message_id)
        .where(
            ParsedSignal.signal_type == SignalType.OPEN,
            ParsedSignal.reject_reason.is_(None),
            posted >= since,
            posted <= until,
        )
    )
    posts: dict[tuple[int, int], list[int]] = {}
    for signal_id, chat_id, message_id in (await uow.session.execute(stmt)).all():
        posts.setdefault((int(chat_id), int(message_id)), []).append(int(signal_id))
    if not posts:
        return SignalTally()

    # Every revision of those posts, accepted or not: an edit's trade belongs
    # to the post, whichever revision opened it.
    revisions = await uow.signals.ids_by_post(set(posts))
    post_of = {sid: post for post, ids in revisions.items() for sid in ids}
    trades: dict[tuple[int, int], list[Trade]] = {}
    for trade in await uow.trades.for_signals(list(post_of)):
        if trade.parsed_signal_id is not None:
            trades.setdefault(post_of[int(trade.parsed_signal_id)], []).append(trade)

    wins = losses = rejected = running = 0
    for post in posts:
        rows = trades.get(post, [])
        closed = [row for row in rows if row.status is TradeStatus.CLOSED]
        if closed:
            net = sum(
                ((row.realized_pnl or ZERO) - (row.fees_paid or ZERO) for row in closed), ZERO
            )
            if net > ZERO:
                wins += 1
            else:
                losses += 1
        elif any(row.status in ACTIVE_TRADE_STATUSES for row in rows):
            running += 1
        else:
            rejected += 1
    return SignalTally(
        signals=wins + losses + rejected,
        wins=wins,
        losses=losses,
        rejected=rejected,
        open=running,
    )


def daily_results(
    closes: Sequence[tuple[dt.datetime, Decimal]],
    *,
    since: dt.datetime,
    until: dt.datetime,
    zone: ZoneInfo,
) -> tuple[DayResult, ...]:
    """Net result per local day, every day of the window present.

    ``closes`` is ``(closed_at, net after fees)`` per trade -- the report's own
    rows, so the bars and the curve cannot disagree.
    """
    first = since.astimezone(zone).date()
    last = until.astimezone(zone).date()
    days: dict[dt.date, list[Decimal]] = {}
    for closed_at, net in closes:
        days.setdefault(closed_at.astimezone(zone).date(), []).append(net)

    out: list[DayResult] = []
    day = first
    while day <= last:
        nets = days.get(day, [])
        out.append(
            DayResult(
                day=day,
                net=sum(nets, ZERO),
                trades=len(nets),
                wins=sum(1 for net in nets if net > ZERO),
            )
        )
        day += dt.timedelta(days=1)
    return tuple(out)


async def balance_series(
    uow: UnitOfWork, *, since: dt.datetime, until: dt.datetime, points: int = BALANCE_POINTS
) -> tuple[BalancePoint, ...]:
    """The accounts' total balance across the window, ``points`` samples long."""
    stmt = (
        uow.accounts.scoped_on(BalanceSnapshot)
        .where(BalanceSnapshot.taken_at >= since - dt.timedelta(hours=1))
        .where(BalanceSnapshot.taken_at <= until)
        .order_by(BalanceSnapshot.taken_at)
    )
    rows = list((await uow.session.execute(stmt)).scalars().all())
    if not rows:
        return ()

    # Only the asset each account holds now: one row per asset is written, and
    # a line that stepped between VST and USDT would be drawing units.
    current: dict[int, str] = {}
    for row in rows:
        current[int(row.exchange_account_id)] = row.asset
    rows = [row for row in rows if row.asset == current[int(row.exchange_account_id)]]

    span = (until - since) / points
    latest: dict[int, Decimal] = {}
    out: list[BalancePoint] = []
    cursor = 0
    for index in range(1, points + 1):
        edge = since + span * index
        while cursor < len(rows) and rows[cursor].taken_at <= edge:
            latest[int(rows[cursor].exchange_account_id)] = rows[cursor].total
            cursor += 1
        if latest:
            out.append(BalancePoint(at=edge, total=sum(latest.values(), ZERO)))
    return tuple(out)


__all__ = [
    "BALANCE_POINTS",
    "BalancePoint",
    "DayResult",
    "SignalTally",
    "balance_series",
    "daily_results",
    "signal_tally",
]
