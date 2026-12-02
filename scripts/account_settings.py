"""Show or change an exchange account's settings. Never its credentials.

    uv run python scripts/account_settings.py
    uv run python scripts/account_settings.py --label bingx-testnet --position-mode hedge

Deliberately separate from ``add_exchange_account.py``. That script handles
secrets and is written around never letting a key touch disk; this one changes
ordinary configuration and should not require re-entering an API key to do it.
Mixing the two would mean either typing a secret to change a leverage default,
or a credential path that runs when no credential was given.

``--position-mode`` is the one that matters. It must match how the venue account
is actually configured: an order shaped for one-way is rejected by a hedge-mode
account and vice versa, and BingX's way of saying so names a ``PositionSide``
field that nothing in this codebase sets. ``scripts/exchange_bracket_demo.py``
compares the two and tells you which way they disagree.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from src.config.logging import configure_logging
from src.config.settings import get_settings
from src.db.models.account import ExchangeAccount
from src.db.session import create_engine, create_session_factory
from src.db.uow import UnitOfWork
from src.domain.enums import MarginMode, PositionMode


def describe(account: ExchangeAccount) -> None:
    print(f"\n  {account.label}  ({account.exchange_code.value}, {account.environment.value})")
    print(f"    {'position mode':20} {account.position_mode.value}")
    print(f"    {'margin mode':20} {account.margin_mode.value}")
    print(f"    {'default leverage':20} {account.default_leverage}")
    print(f"    {'enabled':20} {account.is_enabled}")
    print(f"    {'priority':20} {account.priority}")
    print(f"    {'health':20} {account.health_status.value}")
    print(f"    {'key fingerprint':20} {account.key_fingerprint}")
    print(f"    {'key version':20} {account.key_version}")


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings)

    if settings.owner_telegram_id is None:
        print("OWNER_TELEGRAM_ID is not set. Run scripts/seed.py first.")
        return 1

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
                [account]
                if args.label and (account := await uow.accounts.get_by_label(args.label))
                else list(await uow.accounts.list_enabled())
            )
            if not accounts:
                print(f"No account matching {args.label!r}." if args.label else "No accounts yet.")
                return 1

            changes = {
                "position_mode": PositionMode(args.position_mode) if args.position_mode else None,
                "margin_mode": MarginMode(args.margin_mode) if args.margin_mode else None,
                "default_leverage": args.leverage,
            }
            wanted = {key: value for key, value in changes.items() if value is not None}

            if not wanted:
                for account in accounts:
                    describe(account)
                print("\n  Nothing changed. Pass a setting to change one.")
                return 0

            if len(accounts) > 1:
                print("Changing settings needs one account. Pass --label.")
                return 1

            account = accounts[0]
            describe(account)
            print("\n  Changing:")
            for key, value in wanted.items():
                current = getattr(account, key)
                current_text = getattr(current, "value", current)
                new_text = getattr(value, "value", value)
                print(f"    {key:20} {current_text} -> {new_text}")
                setattr(account, key, value)

            await session.commit()
            print("\n  Saved.")
            describe(account)
    finally:
        await engine.dispose()

    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", help="account label; without it every account is listed")
    parser.add_argument(
        "--position-mode",
        choices=[mode.value for mode in PositionMode],
        help="must match the venue's own setting",
    )
    parser.add_argument("--margin-mode", choices=[mode.value for mode in MarginMode])
    parser.add_argument("--leverage", type=int, help="default leverage")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
