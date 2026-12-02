"""Price trades that were closed "by reconciliation" with a result of zero.

    uv run python scripts/rebook_venue_exits.py            # every such trade
    uv run python scripts/rebook_venue_exits.py 26 51      # just these

Before 2026-09-16 a position the venue closed by an order that was not ours --
the stop BingX attaches to the entry, or a close in its app -- was booked with a
P&L of zero, because the venue's executions could not be read. This asks the
venue for them and books them the way the reconciler now does as it happens,
then re-sums the affected days.

Reads the venue, writes only this database. Prints ids, symbols and amounts.
Safe to repeat. Run it while the service is stopped or running; it touches only
trades that are already closed.
"""

from __future__ import annotations

import asyncio
import sys

from src.config.logging import configure_logging
from src.config.settings import get_settings
from src.db.session import create_engine, create_session_factory
from src.db.uow import UnitOfWork, UnitOfWorkFactory
from src.domain.enums import ExitReason, TradeStatus
from src.runtime.adapters import AdapterPool
from src.trading.bracket import BracketManager
from src.trading.reconciler import Reconciler
from src.trading.trailing import TrailingEngine
from src.trading.updates import OrderUpdates


async def run(wanted: list[int]) -> int:
    settings = get_settings()
    configure_logging(settings)
    engine = create_engine(settings)
    sessions = create_session_factory(engine)
    try:
        async with sessions() as session:
            owners = [int(owner.id) for owner in await UnitOfWork(session, 0).owners.list_all()]
        for owner_id in owners:
            factory = UnitOfWorkFactory(sessions, owner_id)
            pool = AdapterPool(settings, factory)
            await pool.start()
            try:
                brackets = BracketManager(factory, pool)
                updates = OrderUpdates(factory, brackets, TrailingEngine(factory, pool, brackets))
                reconciler = Reconciler(factory, pool, updates, brackets)
                async with factory.read_only() as uow:
                    closed = await uow.trades.page(statuses=[TradeStatus.CLOSED], limit=10_000)
                    candidates = [
                        int(trade.id)
                        for trade in closed
                        if trade.exit_reason is ExitReason.RECONCILED
                        and (not wanted or int(trade.id) in wanted)
                    ]
                for trade_id in sorted(candidates):
                    booked = await reconciler.rebook(trade_id)
                    async with factory.read_only() as uow:
                        trade = await uow.trades.get(trade_id)
                        assert trade is not None
                        reason = trade.exit_reason.value if trade.exit_reason else "-"
                        print(
                            f"  #{trade_id:<5} {trade.symbol:<18} "
                            f"{'booked ' + booked.value if booked else 'nothing to book':<18} "
                            f"{reason:<12} pnl {trade.realized_pnl:>12.4f} "
                            f"fees {trade.fees_paid:>10.4f}"
                        )
            finally:
                await pool.close()
    finally:
        await engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(run([int(arg) for arg in sys.argv[1:]])))
