"""Add or update an exchange account, encrypting its credentials at rest.

    uv run python scripts/add_exchange_account.py --exchange bingx --demo

The key and secret are **typed at an interactive prompt**, never passed as
arguments. That is deliberate:

* a command-line argument lands in shell history and in the process list, where
  any other process on the machine can read it;
* an environment variable is inherited by every child process;
* a file has to be remembered and deleted.

A prompt has none of those problems. The value goes straight into memory, gets
encrypted under ``SST_MASTER_KEY``, and only the ciphertext is written down.

Nothing is committed until the credentials have been proved to work against the
venue with a read-only call, so a typo is a clear error rather than a broken
account discovered later by a failing order.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys

import ccxt.async_support as ccxt

from src.config.logging import configure_logging, get_logger
from src.config.settings import Settings, get_settings
from src.db.models.account import ExchangeAccount
from src.db.session import create_engine, create_session_factory
from src.db.uow import UnitOfWork
from src.domain.enums import Environment, ExchangeCode, HealthStatus, MarginMode, PositionMode
from src.net.http import ccxt_proxy_kwargs
from src.security.crypto import MasterKeyMissingError, SecretBox

log = get_logger(__name__)

#: Venues this project can trade today. Toobit is absent because *ccxt* cannot
#: place a stop on it -- the venue's own API can, so this is a coverage gap
#: rather than a venue limitation, and ADR-004 defers it rather than ruling it
#: out. Until a Toobit transport exists, an account row for it could not be
#: traded safely, so adding one is refused here rather than later.
SUPPORTED = (ExchangeCode.BINGX,)


async def verify(
    settings: Settings,
    *,
    exchange_code: ExchangeCode,
    demo: bool,
    api_key: str,
    api_secret: str,
) -> tuple[bool, str]:
    """Prove the credentials work, using a read-only private call.

    ``fetch_balance`` is the right probe: it is authenticated, so it validates
    the signature, the permissions and the clock; and it changes nothing.
    """
    exchange = getattr(ccxt, exchange_code.value)(
        {
            "apiKey": api_key,
            "secret": api_secret,
            "enableRateLimit": True,
            "timeout": 20_000,
            "options": {"defaultType": "swap"},
            **ccxt_proxy_kwargs(settings),
        }
    )
    if demo:
        # BingX demo trading: the same credentials against open-api-vst.bingx.com,
        # funded with virtual USDT. ccxt swaps the hostname for us.
        exchange.set_sandbox_mode(True)

    try:
        balance = await exchange.fetch_balance()
        usdt = (balance.get("total") or {}).get("USDT")
        return True, f"authenticated; USDT balance {usdt}"
    except ccxt.AuthenticationError as exc:
        return False, f"the venue rejected these credentials: {exc}"
    except ccxt.PermissionDenied as exc:
        return False, f"credentials are valid but lack permission: {exc}"
    except Exception as exc:
        return False, f"{type(exc).__name__}: {exc}"
    finally:
        await exchange.close()


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings)

    if settings.owner_telegram_id is None:
        print("OWNER_TELEGRAM_ID is not set in .env. Run scripts/seed.py first.")
        return 1

    try:
        box = SecretBox.from_settings_value(
            settings.sst_master_key.get_secret_value() if settings.sst_master_key else None
        )
    except MasterKeyMissingError as exc:
        print(str(exc))
        return 1

    exchange_code = ExchangeCode(args.exchange)
    environment = Environment.TESTNET if args.demo else Environment.LIVE
    label = args.label or f"{exchange_code.value}-{environment.value}"

    print(f"Adding {exchange_code.value} account {label!r} ({environment.value}).")
    if environment is Environment.LIVE:
        print()
        print("  This is a LIVE account. Make sure withdrawal permission is DISABLED")
        print("  on this API key before continuing.")
    print()

    api_key, api_secret = _credentials()
    if not api_key or not api_secret:
        print("Both a key and a secret are required. Nothing was saved.")
        return 1

    print("\nVerifying against the venue...")
    ok, detail = await verify(
        settings,
        exchange_code=exchange_code,
        demo=args.demo,
        api_key=api_key,
        api_secret=api_secret,
    )
    print(f"  {detail}")
    if not ok:
        print("\nNothing was saved.")
        return 1

    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            owner = await UnitOfWork(session, owner_id=0).owners.get_by_telegram_id(
                settings.owner_telegram_id
            )
            if owner is None:
                print("No owner row yet. Run scripts/seed.py first.")
                return 1

            uow = UnitOfWork(session, owner_id=owner.id)
            account = await uow.accounts.get_by_label(label)
            if account is None:
                account = uow.accounts.add(
                    ExchangeAccount(
                        label=label,
                        exchange_code=exchange_code,
                        environment=environment,
                        margin_mode=MarginMode.ISOLATED,
                        position_mode=PositionMode(args.position_mode),
                        default_leverage=args.leverage,
                    )
                )
                # The row id is part of the encryption context, so it must exist
                # before the credentials can be sealed.
                await uow.flush()
                action = "created"
            else:
                account.environment = environment
                account.default_leverage = args.leverage
                account.position_mode = PositionMode(args.position_mode)
                # A replaced key is a new key: bump the version so the old
                # ciphertext cannot be replayed under the new one.
                account.key_version += 1
                action = "updated"

            await uow.accounts.set_credentials(
                account, box=box, api_key=api_key, api_secret=api_secret
            )
            account.health_status = HealthStatus.HEALTHY
            await session.commit()

            print(f"\nAccount {action}: id={account.id} label={account.label!r}")
            print(f"  fingerprint  {account.key_fingerprint}")
            print(f"  key version  {account.key_version}")
            print("\nStored encrypted. The plaintext key was never written to disk.")
    finally:
        await engine.dispose()

    return 0


#: Read instead of prompted when these are set.
#:
#: ``getpass`` on Windows reads the *console*, not stdin -- `msvcrt.getwch`, not
#: `sys.stdin` -- so a piped answer is ignored and the script waits forever. That
#: makes the interactive path unusable from any automation, including the remote
#: session that sets up the VPS.
#:
#: Environment rather than an argument on purpose: a command line is visible in
#: the process list to every user on the box and is written to the shell's
#: history file. An environment variable set for one command is neither.
KEY_ENV = "SST_ACCOUNT_KEY"
SECRET_ENV = "SST_ACCOUNT_SECRET"  # noqa: S105 - a variable name, not a credential


def _credentials() -> tuple[str, str]:
    """The key and secret, from the environment or from a prompt."""
    from_env = os.environ.get(KEY_ENV, "").strip(), os.environ.get(SECRET_ENV, "").strip()
    if all(from_env):
        print(f"Reading the credential from {KEY_ENV} / {SECRET_ENV}.")
        return from_env
    return (
        getpass.getpass("API key    (input hidden): ").strip(),
        getpass.getpass("API secret (input hidden): ").strip(),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--exchange",
        choices=[code.value for code in SUPPORTED],
        default=ExchangeCode.BINGX.value,
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="use the venue's demo environment (BingX VST) -- virtual funds, same keys",
    )
    parser.add_argument("--label", help="a name for this account; defaults to exchange-environment")
    parser.add_argument("--leverage", type=int, default=5, help="default leverage (default: 5)")
    parser.add_argument(
        "--position-mode",
        choices=[mode.value for mode in PositionMode],
        default=PositionMode.HEDGE.value,
        help=(
            "must match how the venue account is configured -- an order shaped "
            "for the wrong mode is rejected outright (default: hedge)"
        ),
    )
    args = parser.parse_args()

    if not args.demo:
        confirm = input("This will add a LIVE trading account. Type 'live' to confirm: ")
        if confirm.strip().lower() != "live":
            print("Cancelled.")
            return 1

    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
