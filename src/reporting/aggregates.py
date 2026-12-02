"""What the trading actually did, over a window.

**Realized only.** Every number here comes from closed trades, because an open
one has no result yet -- its "profit" is a mark price, which is a call to the
venue and a number that changes while you read it. A report that mixed the two
would move when nothing happened, and the owner would not be able to tell which
part moved.

**R is the unit that makes trades comparable.** A 40-dollar win on a trade that
risked 20 and a 40-dollar win on one that risked 200 are not the same event, and
totalling them in dollars says they are. ``planned_risk_usd`` was written at
sizing time for exactly this, so R is ``realized / planned_risk`` and the
average is over the trades that have one.

**Drawdown is computed from the equity curve, not guessed from the extremes.**
Peak-to-trough on the *running* total, which is the number that describes what
holding this account felt like. Largest-loss and worst-day are different
questions and neither is this one.

Nothing in this module touches the network, and nothing returns a row.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from src.db.models.trade import Trade
from src.db.uow import UnitOfWork
from src.domain.enums import ExitReason, TradeStatus
from src.domain.money import ZERO

#: A trade only counts once it is finished and actually traded. `denied` and
#: `expired` never reached a venue, so counting them would put a zero in the
#: win-rate denominator for something that was never a trade.
COUNTED: frozenset[TradeStatus] = frozenset({TradeStatus.CLOSED})


@dataclass(frozen=True, slots=True)
class Point:
    """One step of the equity curve."""

    at: dt.datetime
    #: Cumulative realized P&L up to and including this trade.
    equity: Decimal
    trade_id: int


@dataclass(frozen=True, slots=True)
class Closed:
    """One finished trade, reduced to what a distribution needs.

    Emitted because the loop that computes ``avg_r`` already visits every one of
    these -- the average is a summary of a shape, and a screen that shows the
    shape needs the rows the average was taken over. Fetching them again through
    ``/trades`` would be a second query for data this one already held, and it
    would have to re-derive the same window.
    """

    trade_id: int
    channel: str
    symbol: str
    #: ``None`` when the trade recorded no planned risk. Kept in the list rather
    #: than dropped: the row still counts towards net and towards the win rate,
    #: and silently omitting it would make the two disagree.
    r: Decimal | None
    net: Decimal
    exit: str | None
    closed_at: dt.datetime | None = None


@dataclass(frozen=True, slots=True)
class Slice:
    """One row of a breakdown -- by channel, symbol or account."""

    key: str
    label: str
    trades: int = 0
    wins: int = 0
    realized_pnl: Decimal = ZERO
    fees: Decimal = ZERO

    @property
    def win_rate(self) -> Decimal:
        return (Decimal(self.wins) / Decimal(self.trades) * 100) if self.trades else ZERO


@dataclass(frozen=True, slots=True)
class Report:
    """A window of trading, summarised."""

    since: dt.datetime
    until: dt.datetime

    trades: int = 0
    wins: int = 0
    losses: int = 0
    realized_pnl: Decimal = ZERO
    fees: Decimal = ZERO

    #: Average R over the trades that recorded a planned risk. ``None`` rather
    #: than zero when none did: "no data" and "broke even" are different, and a
    #: zero would be read as the second.
    avg_r: Decimal | None = None
    best: Decimal = ZERO
    worst: Decimal = ZERO
    max_drawdown: Decimal = ZERO

    equity: tuple[Point, ...] = ()
    #: Every trade in the window, for the R distribution. An average is a
    #: summary of a shape and the screen draws the shape.
    closed: tuple[Closed, ...] = ()
    by_channel: tuple[Slice, ...] = ()
    by_symbol: tuple[Slice, ...] = ()
    by_account: tuple[Slice, ...] = ()

    @property
    def win_rate(self) -> Decimal:
        return (Decimal(self.wins) / Decimal(self.trades) * 100) if self.trades else ZERO

    @property
    def net(self) -> Decimal:
        """P&L after fees. The number that is actually in the account."""
        return self.realized_pnl - self.fees


@dataclass
class _Bucket:
    trades: int = 0
    wins: int = 0
    pnl: Decimal = ZERO
    fees: Decimal = ZERO
    label: str = ""


def _drawdown(points: Sequence[Point]) -> Decimal:
    """The deepest peak-to-trough on the running total.

    Not the largest single loss, and not the worst day. Those are different
    questions with different answers; this one describes what holding the
    account felt like.
    """
    peak = ZERO
    deepest = ZERO
    for point in points:
        peak = max(peak, point.equity)
        deepest = min(deepest, point.equity - peak)
    return -deepest


async def build_report(uow: UnitOfWork, *, since: dt.datetime, until: dt.datetime) -> Report:
    """Everything the reports tab renders, from one pass over the window.

    One query and one loop rather than a query per statistic: the breakdowns are
    three groupings of the same rows, and asking the database three more times
    for the same trades to group them differently is three more round trips for
    an answer already in memory.
    """
    stmt = (
        uow.trades.scoped()
        .where(
            Trade.status.in_(list(COUNTED)),
            Trade.closed_at.is_not(None),
            Trade.closed_at >= since,
            Trade.closed_at <= until,
        )
        .order_by(Trade.closed_at)
    )
    rows = list((await uow.session.execute(stmt)).scalars().all())

    labels_account = {int(a.id): a.label for a in await uow.accounts.list_all()}
    labels_channel = {
        int(c.id): (c.title or f"#{int(c.id)}") for c in await uow.channels.list_all()
    }

    running = ZERO
    points: list[Point] = []
    wins = losses = 0
    pnl = fees = ZERO
    best: Decimal | None = None
    worst: Decimal | None = None
    r_values: list[Decimal] = []

    channels: dict[str, _Bucket] = {}
    symbols: dict[str, _Bucket] = {}
    accounts: dict[str, _Bucket] = {}
    closed: list[Closed] = []

    for trade in rows:
        result = trade.realized_pnl or ZERO
        fee = trade.fees_paid or ZERO
        # Every per-trade figure is after fees, like ``Report.net``. They were the
        # gross result while the header was net, so the client's report said
        # +35.39 over a curve that ended at +35.39 while the account was 14.76
        # down -- 50 of fees on two trades. Found 2026-09-14.
        net = result - fee
        pnl += result
        fees += fee
        running += net
        points.append(Point(at=trade.closed_at, equity=running, trade_id=int(trade.id)))

        won = net > ZERO
        wins += 1 if won else 0
        losses += 0 if won else 1
        # From the first trade, not from zero: three losing trades had a "best"
        # of 0.00, a trade that never happened.
        best = net if best is None else max(best, net)
        worst = net if worst is None else min(worst, net)

        risk = trade.planned_risk_usd
        r = (net / risk) if risk and risk > ZERO else None
        if r is not None:
            r_values.append(r)

        closed.append(
            Closed(
                trade_id=int(trade.id),
                channel=(
                    labels_channel.get(int(trade.channel_id), "?") if trade.channel_id else "—"
                ),
                symbol=trade.symbol,
                r=r,
                net=net,
                exit=trade.exit_reason.value if trade.exit_reason else None,
                closed_at=trade.closed_at,
            )
        )

        for table, key, label in (
            (
                channels,
                str(trade.channel_id) if trade.channel_id else "none",
                labels_channel.get(int(trade.channel_id)) if trade.channel_id else "—",
            ),
            (symbols, trade.symbol, trade.symbol),
            (
                accounts,
                str(trade.exchange_account_id),
                labels_account.get(int(trade.exchange_account_id), "?"),
            ),
        ):
            bucket = table.setdefault(key, _Bucket(label=label or key))
            bucket.trades += 1
            bucket.wins += 1 if won else 0
            bucket.pnl += result
            bucket.fees += fee

    def slices(table: dict[str, _Bucket]) -> tuple[Slice, ...]:
        return tuple(
            sorted(
                (
                    Slice(
                        key=key,
                        label=bucket.label,
                        trades=bucket.trades,
                        wins=bucket.wins,
                        realized_pnl=bucket.pnl,
                        fees=bucket.fees,
                    )
                    for key, bucket in table.items()
                ),
                key=lambda s: s.realized_pnl,
                reverse=True,
            )
        )

    return Report(
        since=since,
        until=until,
        trades=len(rows),
        wins=wins,
        losses=losses,
        realized_pnl=pnl,
        fees=fees,
        avg_r=(sum(r_values) / Decimal(len(r_values))) if r_values else None,
        best=best if best is not None else ZERO,
        worst=worst if worst is not None else ZERO,
        max_drawdown=_drawdown(points),
        equity=tuple(points),
        closed=tuple(closed),
        by_channel=slices(channels),
        by_symbol=slices(symbols),
        by_account=slices(accounts),
    )


__all__ = ["COUNTED", "Closed", "ExitReason", "Point", "Report", "Slice", "build_report"]
