"""Watch one signal become a position, and then watch it be managed.

    uv run python scripts/execution_smoke.py --account bingx-testnet
    uv run python scripts/execution_smoke.py --account bingx-testnet --signal 42
    uv run python scripts/execution_smoke.py --account bingx-testnet --reconcile-only

Runs the real executor, the real bracket manager and the real reconciler against
a real venue -- the demo one, unless you point it somewhere else on purpose. It
places orders. That is the point: the phase-5 exit criterion is a week of real
signals on the BingX demo account with no invariant violated, and this is how a
single one of those is watched from the outside.

Without ``--signal`` it takes the newest parsed signal that has not been acted
on. With ``--reconcile-only`` it places nothing and just prints the three-way
diff, which is the safe thing to run first on any account you are unsure about.

**It refuses a live account unless you say so twice.** The flag is
``--i-know-this-is-real``, spelled out, because the whole difference between
this script and a mistake is whether the person running it meant it.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

from src.config.logging import configure_logging, force_utf8_stdio, get_logger
from src.config.settings import Settings, get_settings
from src.db.base import utcnow
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import Environment
from src.runtime.adapters import AdapterPool
from src.runtime.db import open_database
from src.runtime.exchanges import open_adapter
from src.trading.bracket import BracketManager
from src.trading.executor import Executor
from src.trading.reconciler import Reconciler
from src.trading.routing import RouteDenial
from src.trading.trailing import TrailingEngine
from src.trading.updates import OrderUpdates

log = get_logger(__name__)

LOOKBACK_MINUTES = 240


def show(label: str, value: object) -> None:
    print(f"  {label:26} {value}")


def rule(title: str) -> None:
    print(f"\n  {title}\n  {'-' * max(len(title), 40)}")


async def newest_unacted(uow: Any) -> int | None:
    import datetime as dt

    since = utcnow() - dt.timedelta(minutes=LOOKBACK_MINUTES)
    rows = await uow.signals.unacted(since=since, limit=1)
    return int(rows[0].id) if rows else None


async def describe_signal(uow: Any, signal_id: int) -> bool:
    signal = await uow.signals.get(signal_id)
    if signal is None:
        print(f"\n  No parsed signal {signal_id}.")
        return False

    rule(f"signal {signal_id}")
    show("symbol", signal.symbol_canonical or signal.symbol_raw)
    show("side", signal.side.value if signal.side else "-- none --")
    show("stop", signal.stop_loss)
    targets = await uow.signals.targets(signal_id)
    show("entries", [str(row.price) for row in targets if row.kind.value == "entry"])
    show("targets", [str(row.price) for row in targets if row.kind.value == "tp"])

    raw = await uow.messages.get(signal.raw_message_id)
    if raw is not None:
        route = await uow.routing.resolve(raw.channel_id)
        if isinstance(route, RouteDenial):
            show("routes to", f"NOT ROUTED -- {route.detail}")
            return False
        account = await uow.accounts.get(route.exchange_account_id)
        show("routes to", f"{route.mode.value} -> {account.label if account else '?'}")
    return True


async def describe_trade(uow: Any, trade_id: int) -> None:
    trade = await uow.trades.get(trade_id)
    if trade is None:
        return
    rule(f"trade {trade_id}")
    show("status", trade.status.value)
    show("symbol / side", f"{trade.symbol} {trade.side.value}")
    show("planned qty", trade.planned_qty)
    show("filled qty", trade.filled_qty)
    show("avg entry", trade.avg_entry_price)
    show("stop", f"{trade.sl_price}  (initial {trade.initial_sl_price})")
    show("stop confirmed", trade.sl_confirmed)
    show("planned risk usd", trade.planned_risk_usd)
    if trade.deny_reason:
        show("denied", f"{trade.deny_reason} {trade.deny_details}")

    orders = await uow.orders.for_trade(trade_id)
    if orders:
        print(f"\n  {'purpose':8} {'status':18} {'amount':>14} {'trigger':>14}  client id")
        print(f"  {'-' * 8} {'-' * 18} {'-' * 14} {'-' * 14}  {'-' * 30}")
        for order in sorted(orders, key=lambda row: row.id):
            trigger = order.trigger_price if order.trigger_price is not None else order.price
            print(
                f"  {order.purpose.value:8} {order.status.value:18} "
                f"{order.amount:>14} {trigger if trigger is not None else '-':>14}  "
                f"{order.client_order_id}"
            )


async def confirm(signal_id: int, label: str) -> bool:
    """Ask, in a thread. ``input()`` blocks, and this coroutine holds a venue.

    Blocking the loop here would stall the very adapter this script is about to
    place an order through -- and the project fails a test for doing it
    anywhere else, so it is not going to do it here either.
    """
    print(f"\n  This will place orders for signal {signal_id} on {label!r}.")
    answer = await asyncio.to_thread(input, "  Type 'go' to continue: ")
    return answer.strip().lower() == "go"


def build_stack(
    settings: Settings, uow_factory: UnitOfWorkFactory, pool: AdapterPool
) -> tuple[Executor, BracketManager, Reconciler]:
    brackets = BracketManager(uow_factory, pool)
    trailing = TrailingEngine(uow_factory, pool, brackets)
    updates = OrderUpdates(uow_factory, brackets, trailing)
    return (
        Executor(uow_factory, pool),
        brackets,
        Reconciler(uow_factory, pool, updates, brackets),
    )


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings)

    async with (
        open_database(settings) as (_engine, uow_factory),
        open_adapter(settings, label=args.account) as (account, adapter),
    ):
        if account.environment is Environment.LIVE and not args.i_know_this_is_real:
            print(
                f"\n  {account.label!r} is a LIVE account and this script places orders."
                "\n  Re-run with --i-know-this-is-real if that is what you meant."
            )
            return 1

        rule("account")
        show("label", account.label)
        show("venue / environment", f"{account.exchange_code.value} / {account.environment.value}")
        balance = await adapter.fetch_balance()
        show("balance", f"{balance.total} {balance.settle_asset}  (free {balance.free})")

        pool = AdapterPool(settings, uow_factory)
        pool.attach(account.id, adapter, label=account.label)
        await pool.check_health()
        executor, brackets, reconciler = build_stack(settings, uow_factory, pool)

        rule("reconcile")
        report = await reconciler.run_once()
        for item in report.accounts:
            show("account", item.account_id)
            show("  settled", item.settled or "-")
            show("  never placed", item.never_placed or "-")
            show("  adopted", item.adopted or "-")
            show("  closed out", item.closed_out or "-")
            show("  orphans cancelled", item.cancelled_orphans or "-")
            show("  error", item.error or "-")
        if args.reconcile_only:
            return 0

        async with uow_factory.read_only() as uow:
            signal_id = args.signal or await newest_unacted(uow)
            if signal_id is None:
                print("\n  Nothing to execute: no unacted signal in the last 4 hours.")
                print("  Post one in a watched channel, or pass --signal <id>.")
                return 0
            if not await describe_signal(uow, signal_id):
                return 1

        if not args.yes and not await confirm(signal_id, account.label):
            print("  Nothing placed.")
            return 0

        rule("execute")
        outcomes = await executor.execute_signal(signal_id)
        if not outcomes:
            print("  The signal produced no outcome -- not routed, or not an OPEN signal.")
            return 1

        for outcome in outcomes:
            show("account", outcome.account_id)
            show("  status", outcome.status.value)
            show("  detail", outcome.detail or "-")
            for warning in outcome.warnings:
                show("  warning", warning)
            if outcome.trade_id is None:
                continue

            if outcome.opened:
                rule("bracket")
                sync = await brackets.sync(outcome.trade_id)
                show("placed", sync.placed or "-")
                show("already correct", sync.already_correct or "-")
                show("failed", sync.failed or "-")
                show("protected", sync.protected)
                for note in sync.notes:
                    show("note", note)

            async with uow_factory.read_only() as uow:
                await describe_trade(uow, outcome.trade_id)

        print("\n  Done. The position is now managed by the running bot, if one is up.")
        print("  This script does not watch it: start the app for that.")
        return 0


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", help="account label; omit for the highest-priority one")
    parser.add_argument("--signal", type=int, help="parsed signal id; omit for the newest unacted")
    parser.add_argument(
        "--reconcile-only", action="store_true", help="print the diff and place nothing"
    )
    parser.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    parser.add_argument(
        "--i-know-this-is-real",
        action="store_true",
        help="required to run against an account whose environment is live",
    )
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
