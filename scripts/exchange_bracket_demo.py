"""Prove, against the real venue, that the stop rides on the entry.

    uv run python scripts/exchange_bracket_demo.py
    uv run python scripts/exchange_bracket_demo.py --mode position

This is phase 2's exit criterion. Everything else is tested against a stub or a
simulator; this is the one place the claim "the venue holds our stop from the
moment the position exists" is checked against BingX itself.

Two modes:

``resting`` (the default)
    Places a limit entry far below the market, carrying an attached stop, at the
    smallest size the venue accepts. Nothing fills. The order appears in the
    BingX app, is read back **by our own client order id** -- which is the
    ambiguous-timeout recovery path, and on BingX means sweeping the order lists
    because the venue cannot look one up directly -- and is then cancelled.

``position``
    The stronger proof. Opens a real minimum-size position at market with an
    attached stop, then asks the venue whether it is holding that stop.

    Read the timing it prints carefully. It is how long *we* took to observe the
    stop -- one ``create_order`` round trip, then a polling loop that sleeps half
    a second between ``fetch_open_orders`` calls -- so a second or two is normal
    and expected. It is **not** a naked window. The stop travelled inside the
    entry request, so the venue created position and stop together and there was
    no moment when one existed without the other. Conflating the two would
    corrupt ``sst_unprotected_position_seconds``, which is this project's single
    most important safety metric, so the distinction is worth being pedantic
    about.

    The position is closed and the leftovers cancelled before the script exits,
    including on the way out of an error.

**Demo accounts only.** The script refuses a live account outright. It exists to
prove a mechanism, and proving it with real money is not the trade -- the live
pilot is phase 9 and has its own checklist.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import uuid
from decimal import Decimal

from src.config.logging import configure_logging
from src.config.settings import get_settings
from src.domain.enums import Environment, OrderPurpose, OrderSide, OrderType, Side
from src.exchanges.errors import ExchangeError
from src.exchanges.models import RoundDir
from src.exchanges.port import (
    EntryRequest,
    ExchangeAdapter,
    OrderSnapshot,
    StopSpec,
    make_client_order_id,
)
from src.runtime.exchanges import (
    AccountNotFoundError,
    align_account,
    check_alignment,
    open_adapter,
)

DEFAULT_SYMBOL = "BTC/USDT:USDT"

#: Far enough below the market that it will not fill while someone looks at it.
RESTING_ENTRY_DISCOUNT = Decimal("0.20")
RESTING_STOP_DISCOUNT = Decimal("0.25")
#: A real stop on a real position: close enough to be plausible, far enough not
#: to be hit while the script is still running.
POSITION_STOP_DISCOUNT = Decimal("0.05")


def nonce() -> str:
    return uuid.uuid4().hex[:8]


def show(label: str, value: object) -> None:
    print(f"  {label:26} {value}")


async def describe_account(adapter: ExchangeAdapter, symbol: str) -> tuple[Decimal, Decimal]:
    """Print what we are about to trade against. Returns (price, min amount)."""
    balance = await adapter.fetch_balance()
    price = await adapter.mark_price(symbol)
    spec = adapter.spec(symbol)
    minimum = spec.min_tradable_amount(price)

    show("settle asset", balance.settle_asset)
    show("balance", f"{balance.total} {balance.settle_asset}")
    show("equity (sizing base)", f"{balance.sizing_base} {balance.settle_asset}")
    show("mark price", price)
    show("tick / step", f"{spec.tick_size} / {spec.step_size}")
    show("min tradable", f"{minimum} ({spec.notional(price, minimum):.2f} notional)")
    return price, minimum


def find_stop(orders: list[OrderSnapshot]) -> OrderSnapshot | None:
    """The venue's own record of the stop that rode in on the entry.

    Matched by trigger price and reduce-only rather than by client order id: a
    stop the venue created from an attached bracket is the venue's order, and it
    carries the venue's id, not ours.
    """
    for order in orders:
        if order.reduce_only and order.trigger_price:
            return order
    return None


async def run_resting(adapter: ExchangeAdapter, symbol: str, hold: int) -> int:
    price, amount = await describe_account(adapter, symbol)
    spec = adapter.spec(symbol)

    # A buy limit rounds DOWN and its stop rounds UP: both toward safety.
    entry_price = spec.round_price(price * (1 - RESTING_ENTRY_DISCOUNT), RoundDir.DOWN)
    stop_price = spec.round_price(price * (1 - RESTING_STOP_DISCOUNT), RoundDir.UP)
    client_order_id = make_client_order_id(
        trade_id=0, purpose=OrderPurpose.ENTRY, leg=0, nonce=nonce()
    )

    print("\nPlacing a resting entry with its stop attached")
    show("client order id", client_order_id)
    show("entry (limit)", entry_price)
    show("stop (attached)", stop_price)
    show("amount", amount)

    spec.validate(entry_price, amount)
    ack = await adapter.place_entry(
        EntryRequest(
            symbol=symbol,
            side=OrderSide.BUY,
            amount=amount,
            client_order_id=client_order_id,
            order_type=OrderType.LIMIT,
            price=entry_price,
            stop_loss=StopSpec(trigger_price=stop_price),
        )
    )
    show("exchange order id", ack.exchange_order_id)
    show("status", ack.status.value)
    show("stop attached", ack.stop_attached)

    try:
        print("\nReading it back by OUR id (the ambiguous-timeout recovery path)")
        found = await adapter.find_order_by_client_id(symbol, client_order_id)
        if found is None:
            print("  NOT FOUND -- the recovery path is broken; this is a phase-2 blocker.")
            return 1
        show("found", f"{found.exchange_order_id} status={found.status.value}")
        show("price / trigger", f"{found.price} / {found.trigger_price}")

        print(f"\n  Open the BingX app now -- the order is there. Holding {hold}s.")
        await asyncio.sleep(hold)
    finally:
        print("\nCancelling")
        await adapter.cancel_order(
            symbol, client_order_id=client_order_id, exchange_order_id=ack.exchange_order_id
        )
        remaining = await adapter.fetch_open_orders(symbol)
        show("orders left on the book", len(remaining))

    return 0


async def run_position(adapter: ExchangeAdapter, symbol: str, hold: int) -> int:
    price, amount = await describe_account(adapter, symbol)
    spec = adapter.spec(symbol)

    stop_price = spec.round_price(price * (1 - POSITION_STOP_DISCOUNT), RoundDir.UP)
    client_order_id = make_client_order_id(
        trade_id=0, purpose=OrderPurpose.ENTRY, leg=0, nonce=nonce()
    )

    print("\nOpening a real position with its stop attached")
    show("client order id", client_order_id)
    show("entry", "market")
    show("stop (attached)", stop_price)
    show("amount", amount)

    spec.validate(price, amount)
    opened_at = time.monotonic()
    ack = await adapter.place_entry(
        EntryRequest(
            symbol=symbol,
            side=OrderSide.BUY,
            amount=amount,
            client_order_id=client_order_id,
            stop_loss=StopSpec(trigger_price=stop_price),
        )
    )
    show("exchange order id", ack.exchange_order_id)
    show("status", ack.status.value)

    exit_code = 1
    try:
        print("\nAsking the venue whether it is holding the stop")
        stop: OrderSnapshot | None = None
        for _ in range(10):
            stop = find_stop(list(await adapter.fetch_open_orders(symbol)))
            if stop is not None:
                break
            await asyncio.sleep(0.5)

        naked_seconds = time.monotonic() - opened_at
        if stop is None:
            print("  NO STOP ON THE VENUE -- the position is unprotected.")
            print("  This is exactly the failure the whole design exists to prevent.")
        else:
            show("venue stop order id", stop.exchange_order_id)
            show("trigger price", stop.trigger_price)
            show("reduce only", stop.reduce_only)
            show("we saw it after", f"{naked_seconds:.2f}s  (our polling, not a naked window)")
            print("\n  The venue holds the stop. It survives this process dying.")
            print("  The stop rode inside the entry request, so position and stop")
            print("  were created together -- there was no moment with only one.")
            exit_code = 0

        positions = await adapter.fetch_positions([symbol])
        for position in positions:
            show("position", f"{position.side.value} {position.contracts} @ {position.entry_price}")

        print(f"\n  Open the BingX app now -- position and stop are both there. Holding {hold}s.")
        await asyncio.sleep(hold)
    finally:
        print("\nClosing the position and clearing the book")
        try:
            await adapter.close_position(
                symbol,
                Side.LONG,
                client_order_id=make_client_order_id(
                    trade_id=0, purpose=OrderPurpose.CLOSE, leg=0, nonce=nonce()
                ),
            )
        except ExchangeError as exc:
            print(f"  close_position: {exc}")
        await adapter.cancel_all(symbol)

        left_open = list(await adapter.fetch_positions([symbol]))
        show("positions left open", len(left_open))
        show("orders left on the book", len(await adapter.fetch_open_orders(symbol)))
        if left_open:
            print("\n  A POSITION IS STILL OPEN. Close it by hand in the BingX app.")
            exit_code = 1

    return exit_code


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings)

    try:
        async with open_adapter(settings, label=args.label) as (account, adapter):
            print(f"\n{'=' * 68}")
            print(f"{account.label}  ({account.exchange_code.value}, {account.environment.value})")
            print("=" * 68)

            if account.environment is not Environment.TESTNET:
                print(
                    "\n  This account is not a demo account, and this script places real\n"
                    "  orders. Refusing. Add a demo account with:\n"
                    "    uv run python scripts/add_exchange_account.py --demo"
                )
                return 1

            caps = adapter.capabilities
            show("can hold a stop", caps.can_hold_stop)
            show("stop rides on entry", caps.stop_on_entry)
            show("lookup by our id", caps.fetch_order_by_client_id)
            if not caps.stop_on_entry:
                print("\n  This venue cannot attach a stop to an entry. Nothing to prove here.")
                return 1

            problems = await check_alignment(adapter, account)
            if problems:
                for problem in problems:
                    show("MISALIGNED", problem)
                if not args.align:
                    print(
                        "\n  The venue's settings disagree with this account's.\n"
                        "  This system runs one-way mode -- the database's open-position\n"
                        "  index depends on it -- and in hedge mode every order is\n"
                        "  rejected. Re-run with --align to change the settings above on\n"
                        "  the exchange, or change them yourself in the BingX app."
                    )
                    return 1
                for problem in await align_account(adapter, account):
                    show("aligned", problem.setting)

            if args.mode == "position":
                return await run_position(adapter, args.symbol, args.hold)
            return await run_resting(adapter, args.symbol, args.hold)
    except AccountNotFoundError as exc:
        print(f"\n{exc}")
        return 1
    except ExchangeError as exc:
        print(f"\n{type(exc).__name__}: {exc}")
        return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("resting", "position"),
        default="resting",
        help="resting: a limit order that never fills. position: a real position, closed after.",
    )
    parser.add_argument(
        "--label", help="account label; default is the highest-priority enabled one"
    )
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL, help=f"default: {DEFAULT_SYMBOL}")
    parser.add_argument(
        "--hold",
        type=int,
        default=20,
        help="seconds to leave it in place so it can be seen in the app (default: 20)",
    )
    parser.add_argument(
        "--align",
        action="store_true",
        help="change the venue's settings to match this account's row",
    )
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
