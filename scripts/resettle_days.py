"""Recompute every closed trade and re-sum the days they closed on.

    uv run python scripts/resettle_days.py

For a database written before closes reached ``daily_stat`` (fixed 2026-09-14),
and before a trade's P&L and fees were derived from its order rows when the
venue sent no fill rows. Both are recomputations from rows already stored, so
this is safe to run any number of times: the second run prints the same numbers
and changes nothing.

Asks no venue anything, and prints only trade ids, symbols and amounts.
"""

from __future__ import annotations

import asyncio
import sys

from src.config.logging import configure_logging
from src.config.settings import get_settings
from src.db.session import create_engine, create_session_factory
from src.db.uow import UnitOfWork
from src.domain.enums import TradeStatus
from src.trading.daily import settle_day
from src.trading.fills import refresh


async def run() -> int:
    settings = get_settings()
    configure_logging(settings)

    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            owners = await UnitOfWork(session, owner_id=0).owners.list_all()
            for owner in owners:
                uow = UnitOfWork(session, owner_id=owner.id)
                closed = await uow.trades.page(statuses=[TradeStatus.CLOSED], limit=10_000)
                for trade in sorted(closed, key=lambda row: row.id):
                    await refresh(uow, int(trade.id))
                    await settle_day(uow, trade)
                    exit_reason = trade.exit_reason.value if trade.exit_reason else "-"
                    print(
                        f"  #{trade.id:<5} {trade.symbol:<16} {exit_reason:<12} "
                        f"pnl {trade.realized_pnl:>12.4f}  fees {trade.fees_paid:>10.4f}"
                    )
            await session.commit()
            print(f"\n  {sum(1 for _ in owners)} owner(s) re-settled.")
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run()))
