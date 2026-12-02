"""Read-only reconnaissance against a configured exchange account.

    uv run python scripts/exchange_smoke.py
    uv run python scripts/exchange_smoke.py --label bingx-testnet --symbol ETH/USDT:USDT

Places nothing, cancels nothing, changes nothing. It answers the questions the
execution layer will need answered before it can size a single order:

* which asset the balance is actually denominated in -- BingX's demo funds are
  VST, not USDT, and sizing against the wrong ticker silently yields zero;
* what the venue's precision rules are for a symbol, since every price and
  quantity we send has to be rounded to them;
* how far our clock is from the venue's, because a signed request outside the
  recv window is rejected with an error that looks like bad credentials;
* whether the account already holds positions or resting orders, which the
  reconciler will have to adopt on first run.

Credentials are read from the database and decrypted in memory. They are never
printed, and the plaintext never leaves this process.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from decimal import Decimal
from typing import Any

import ccxt.async_support as ccxt

from src.config.logging import configure_logging
from src.config.settings import Settings, get_settings
from src.db.models.account import ExchangeAccount
from src.db.session import create_engine, create_session_factory
from src.db.uow import UnitOfWork
from src.domain.enums import Environment
from src.net.http import ccxt_proxy_kwargs
from src.security.crypto import SecretBox

DEFAULT_SYMBOL = "BTC/USDT:USDT"


def build_client(
    settings: Settings, account: ExchangeAccount, api_key: str, api_secret: str
) -> Any:
    exchange = getattr(ccxt, account.exchange_code.value)(
        {
            "apiKey": api_key,
            "secret": api_secret,
            "enableRateLimit": True,
            "timeout": 20_000,
            "options": {"defaultType": "swap"},
            **ccxt_proxy_kwargs(settings),
        }
    )
    if account.environment is Environment.TESTNET:
        exchange.set_sandbox_mode(True)
    return exchange


async def probe(name: str, coro: Any) -> tuple[bool, Any]:
    """Run one read-only call, turning failure into a reportable line.

    Each probe is independent: a venue that does not implement one of these
    should still tell us about the rest.
    """
    try:
        return True, await coro
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"


def show(label: str, ok: bool, value: Any) -> None:
    print(f"  {label:24} {'' if ok else 'FAILED  '}{value}")


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings)

    if settings.owner_telegram_id is None or settings.sst_master_key is None:
        print("OWNER_TELEGRAM_ID and SST_MASTER_KEY must be set. See RUNBOOK.md.")
        return 1

    box = SecretBox.from_settings_value(settings.sst_master_key.get_secret_value())
    engine = create_engine(settings)
    factory = create_session_factory(engine)

    try:
        async with factory() as session:
            owner = await UnitOfWork(session, owner_id=0).owners.get_by_telegram_id(
                settings.owner_telegram_id
            )
            if owner is None:
                print("No owner row. Run scripts/seed.py first.")
                return 1

            uow = UnitOfWork(session, owner_id=owner.id)
            accounts = (
                ([a] if (a := await uow.accounts.get_by_label(args.label)) else [])
                if args.label
                else list(await uow.accounts.list_enabled())
            )

            if not accounts:
                print("No matching exchange account. Add one with:")
                print("  uv run python scripts/add_exchange_account.py --demo")
                return 1

            for account in accounts:
                credentials = uow.accounts.credentials(account, box=box)
                await inspect_account(settings, account, credentials, args.symbol)
    finally:
        await engine.dispose()

    return 0


async def inspect_account(
    settings: Settings, account: ExchangeAccount, credentials: Any, symbol: str
) -> None:
    print(f"\n{'=' * 68}")
    print(f"{account.label}  ({account.exchange_code.value}, {account.environment.value})")
    print("=" * 68)

    exchange = build_client(settings, account, credentials.api_key, credentials.api_secret)
    try:
        base_url = (exchange.urls.get("api") or {}).get("swap")
        print(f"  {'endpoint':24} {base_url}")
        print(f"  {'proxy':24} {ccxt_proxy_kwargs(settings) or 'direct'}")

        # -- clock ---------------------------------------------------------
        local_before = time.time() * 1000
        ok, server_time = await probe("time", exchange.fetch_time())
        if ok:
            skew = server_time - (local_before + time.time() * 1000) / 2
            note = "" if abs(skew) < 1000 else "   <-- too large, signed requests will fail"
            show("clock skew (ms)", True, f"{skew:.0f}{note}")
        else:
            show("clock skew", False, server_time)

        # -- balance -------------------------------------------------------
        ok, balance = await probe("balance", exchange.fetch_balance())
        if ok:
            totals = {
                asset: amount for asset, amount in (balance.get("total") or {}).items() if amount
            }
            show("balance (non-zero)", True, totals or "empty")
            if totals:
                print(f"  {'':24} settle asset is {' / '.join(totals)}")
        else:
            show("balance", False, balance)

        # -- markets and precision ----------------------------------------
        ok, _ = await probe("markets", exchange.load_markets())
        if not ok:
            show("markets", False, _)
        else:
            swaps = [m for m in exchange.markets.values() if m.get("swap")]
            show("swap markets", True, len(swaps))
            market = exchange.markets.get(symbol)
            if market is None:
                show(symbol, False, "not listed on this venue")
            else:
                limits = market.get("limits") or {}
                precision = market.get("precision") or {}
                print(f"\n  {symbol}")
                for key, value in (
                    ("contract size", market.get("contractSize")),
                    ("tick size", precision.get("price")),
                    ("step size", precision.get("amount")),
                    ("min amount", (limits.get("amount") or {}).get("min")),
                    ("min cost", (limits.get("cost") or {}).get("min")),
                    ("max leverage", (limits.get("leverage") or {}).get("max")),
                ):
                    print(f"    {key:22} {value}")

            ok, ticker = await probe("ticker", exchange.fetch_ticker(symbol))
            if ok:
                last = ticker.get("last")
                print(f"    {'last price':22} {last}")
                min_cost = (
                    ((exchange.markets.get(symbol) or {}).get("limits") or {})
                    .get("cost", {})
                    .get("min")
                )
                min_amt = (
                    ((exchange.markets.get(symbol) or {}).get("limits") or {})
                    .get("amount", {})
                    .get("min")
                )
                if last and min_amt:
                    notional = Decimal(str(min_amt)) * Decimal(str(last))
                    print(f"    {'smallest order':22} ~{notional:.2f} USDT notional")
                    if min_cost:
                        print(f"    {'venue min cost':22} {min_cost}")

        # -- existing state the reconciler would adopt ----------------------
        print()
        ok, positions = await probe("positions", exchange.fetch_positions())
        show(
            "open positions",
            ok,
            len([p for p in positions if p.get("contracts")]) if ok else positions,
        )
        ok, orders = await probe("open orders", exchange.fetch_open_orders(symbol))
        show("resting orders", ok, len(orders) if ok else orders)
    finally:
        await exchange.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", help="one account by label; default is every enabled account")
    parser.add_argument("--symbol", default=DEFAULT_SYMBOL, help=f"default: {DEFAULT_SYMBOL}")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
