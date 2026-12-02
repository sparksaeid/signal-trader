"""The day's closed-trade counters, summed from the trades rather than added to.

``daily_stat`` carries a stop-loss count the daily-limit gate reads under its
lock, and the take-profit count, realized P&L and fees that ``/status``, the
dashboard and the nightly summary show. **Nothing ever wrote them.**
``DailyStatRepository.record_close`` existed, and ``_announce_close`` said in
its docstring that the counters moved there, but no code called it. On the
client's demo account on 2026-09-13 a BTC long closed on its stop and an ETH
short closed on its targets, and the day's row still read 0 / 0 / 0.00 -- which
meant the owner's "at most two stop-losses a day" limit could never engage.

Re-summed, not incremented. A trade is recomputed many times -- every stream
event, every verification, every reconcile pass -- and its P&L can still move
after it closed, when a late fee or fill arrives. An increment would have to
know which of those calls is the first, and get it right across a crash. A sum
over the day's closed trades is the same answer however often it runs, and
running it again over old days is the backfill.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from src.config.timezones import DEFAULT_TIMEZONE, ensure
from src.db.models.trade import Trade
from src.db.uow import UnitOfWork
from src.domain.enums import ExitReason, TradeStatus

#: A day's "stop-losses taken": the exits that are a loss by construction.
#: A trailed stop is not one -- trailing only ever moves the stop to the entry or
#: beyond it -- and a manual, reconciled or emergency close is neither a target
#: nor a stop, so it is counted in the money and in no tally.
STOP_EXITS: frozenset[ExitReason] = frozenset({ExitReason.SL, ExitReason.LIQUIDATION})
#: A day's targets: the exits that ended in the direction the signal called.
TARGET_EXITS: frozenset[ExitReason] = frozenset({ExitReason.TP, ExitReason.TRAILING_SL})


async def settle_day(uow: UnitOfWork, trade: Trade) -> None:
    """Re-sum the counters of the day ``trade`` closed on, for its account.

    The day is the owner's calendar day, the same one the executor's gates use
    when they lock the row, so a stop taken at 01:00 Tehran counts against the
    day the next signal will be judged on.
    """
    if trade.status is not TradeStatus.CLOSED or trade.closed_at is None:
        return
    await settle_day_at(
        uow, exchange_account_id=int(trade.exchange_account_id), moment=trade.closed_at
    )


async def settle_day_at(uow: UnitOfWork, *, exchange_account_id: int, moment: dt.datetime) -> None:
    """Re-sum one account's counters for the owner's day ``moment`` falls on.

    Separate from :func:`settle_day` for the trade that *stops* counting on a
    day: a trade closed by mistake and then reopened is no longer closed, so
    there is no closing time to take the day from -- only the one it had.
    """
    owner = await uow.owners.get(uow.owner_id)
    timezone = owner.timezone if owner is not None else DEFAULT_TIMEZONE
    zone = await ensure(timezone)
    day = moment.astimezone(zone).date()
    start = dt.datetime.combine(day, dt.time.min, tzinfo=zone)
    end = dt.datetime.combine(day + dt.timedelta(days=1), dt.time.min, tzinfo=zone)

    # The trade's own new numbers are in this session and not yet in the table.
    await uow.session.flush()
    closed = await uow.trades.closed_between(
        exchange_account_id=exchange_account_id, start=start, end=end
    )

    stat = await uow.daily_stats.get_for_update(
        exchange_account_id=exchange_account_id, stat_date=day, timezone=timezone
    )
    stat.sl_count = sum(1 for row in closed if row.exit_reason in STOP_EXITS)
    stat.tp_count = sum(1 for row in closed if row.exit_reason in TARGET_EXITS)
    stat.realized_pnl_usd = sum((row.realized_pnl for row in closed), Decimal(0))
    stat.fees_usd = sum((row.fees_paid for row in closed), Decimal(0))


__all__ = ["STOP_EXITS", "TARGET_EXITS", "settle_day", "settle_day_at"]
