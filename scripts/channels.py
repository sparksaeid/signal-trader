"""Manage channels, and see where each one's signals would actually go.

    uv run python scripts/channels.py list
    uv run python scripts/channels.py available
    uv run python scripts/channels.py defaults
    uv run python scripts/channels.py defaults --mode monitoring --monitoring-account bingx-testnet
    uv run python scripts/channels.py add @cryptosdo 2491756266
    uv run python scripts/channels.py add --all
    uv run python scripts/channels.py set 3 --mode trading
    uv run python scripts/channels.py set 3 --account bingx-live --reset-mode

This is what the Mini App will do, driven from a terminal until it exists. The
API it will call is the same code underneath, so anything provable here is
provable there.

Merged from an earlier ``add_channel.py``, which did half of this by a different
route. Two commands for one job is the defect this project criticised in the
reference -- two encoders for one value, kept in sync by hand, which is how
``Buy_Sell`` and ``Buy/Sell`` came to disagree there -- and it had no business
surviving in a codebase that says so out loud.

**`list` is the one worth running.** It does not print the stored columns -- it
prints the *resolved route*: the account each channel's next signal would reach,
after the whole chain has been applied, and where each value came from. A
settings screen that shows stored values cannot answer "so what happens if a
signal arrives right now", which is the only question anybody has.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from decimal import Decimal
from typing import Any

from src.config.logging import configure_logging, force_utf8_stdio
from src.config.settings import Settings, get_settings
from src.db.models.channel import Channel
from src.domain.enums import ChannelMode
from src.ingestion.channels import AddChannelError, apply_to, resolve
from src.ingestion.identity import bare_chat_id
from src.runtime.db import open_database
from src.trading.routing import RouteDenial

INHERITED = "inherited"


def show(label: str, value: object) -> None:
    print(f"  {label:26} {value}")


async def _account_label(uow: Any, account_id: int | None) -> str:
    if account_id is None:
        return "-- none --"
    account = await uow.accounts.get(account_id)
    if account is None:
        return f"#{account_id} (missing)"
    return f"{account.label} ({account.environment.value})"


def _client(settings: Settings) -> Any:
    """The userbot session, which is what makes a private channel readable."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    from src.net.http import telethon_proxy

    if settings.telethon_session_string is None:
        raise SystemExit("TELETHON_SESSION_STRING is not set. Run scripts/login_telethon.py")
    return TelegramClient(
        StringSession(settings.telethon_session_string.get_secret_value()),
        settings.telegram_api_id,
        settings.telegram_api_hash.get_secret_value() if settings.telegram_api_hash else "",
        proxy=telethon_proxy(settings),
    )


async def _dialogs(client: Any) -> list[Any]:
    """Every channel and group the account can read.

    This is the tap-to-add list, and the reason it is the primary route: a
    private channel has no username to type, and the account already being a
    member is exactly what makes it readable at all.
    """
    from telethon.tl.types import Channel as TgChannel
    from telethon.tl.types import Chat as TgChat

    found: list[Any] = []
    async for dialog in client.iter_dialogs(limit=300):
        if isinstance(dialog.entity, TgChannel | TgChat):
            found.append(dialog.entity)
    return found


async def cmd_list(uow: Any) -> int:
    channels = list(await uow.channels.list_all())
    if not channels:
        print("\n  No channels yet. See what is available:  scripts/channels.py available")
        return 0

    defaults = await uow.defaults.ensure(uow.owner_id)
    print(f"\n  {len(channels)} channels\n")
    for channel in channels:
        route = await uow.routing.resolve(channel.id)
        name = (channel.username and f"@{channel.username}") or (channel.title or "?")
        state = "on " if channel.is_enabled else "OFF"
        print(f"  [{channel.id}] {state} {name[:34]:36} id={channel.tg_chat_id}")

        if isinstance(route, RouteDenial):
            print(f"        -> NOT ROUTED: {route.code} -- {route.detail}")
            continue

        origin = "channel" if channel.mode is not None else INHERITED
        account = await _account_label(uow, route.exchange_account_id)
        print(f"        -> {route.mode.value.upper():10} ({origin})  account: {account}")
        if route.size_multiplier != Decimal(1) or route.invert_side:
            print(
                f"           size x{route.size_multiplier}"
                f"{'  INVERTED' if route.invert_side else ''}"
            )

    print("\n  defaults for anything not overridden above:")
    show("new channels start in", defaults.default_channel_mode.value)
    show("monitoring account", await _account_label(uow, defaults.monitoring_account_id))
    show("trading account", await _account_label(uow, defaults.trading_account_id))
    show("size multiplier", defaults.default_size_multiplier)
    return 0


async def cmd_available(uow: Any, settings: Settings) -> int:
    """What the account is in, and which of those are registered.

    Membership is not intent. The account is in several channels; only the
    registered ones are read, and only the enabled ones are parsed -- one of the
    channels this account joined is mostly referral advertising, and enabling it
    would spend model calls on noise.
    """
    async with _client(settings) as client:
        entities = await _dialogs(client)

    registered = {row.tg_chat_id: row for row in await uow.channels.list_all()}
    print(f"\n  {len(entities)} readable, {len(registered)} registered\n")
    print(f"  {'state':10} {'id':>13}  {'@username / private':26} title")
    print(f"  {'-' * 10} {'-' * 13}  {'-' * 26} {'-' * 28}")

    for entity in entities:
        bare = bare_chat_id(int(entity.id))
        row = registered.get(bare)
        state = "-" if row is None else ("watched" if row.is_enabled else "off")
        username = getattr(entity, "username", None)
        handle = f"@{username}" if username else "-- private --"
        title = (getattr(entity, "title", "") or "")[:28]
        print(f"  {state:10} {bare:>13}  {handle:26} {title}")

    print("\n  'watched' is read and parsed; 'off' is registered but skipped; '-' is unregistered.")
    print("  Register one:  scripts/channels.py add <@username or id>")
    return 0


async def cmd_defaults(uow: Any, args: argparse.Namespace) -> int:
    changes: dict[str, object] = {}
    if args.mode:
        changes["default_channel_mode"] = ChannelMode(args.mode)
    for flag, field in (
        (args.monitoring_account, "monitoring_account_id"),
        (args.trading_account, "trading_account_id"),
    ):
        if flag:
            account = await uow.accounts.get_by_label(flag)
            if account is None:
                print(f"\n  No account labelled {flag!r}.")
                return 1
            changes[field] = account.id
    if args.size_multiplier is not None:
        changes["default_size_multiplier"] = Decimal(str(args.size_multiplier))

    defaults = (
        await uow.defaults.update(uow.owner_id, **changes)
        if changes
        else await uow.defaults.ensure(uow.owner_id)
    )

    print("\n  Owner defaults" + ("  (updated)" if changes else ""))
    show("new channels start in", defaults.default_channel_mode.value)
    show("monitoring account", await _account_label(uow, defaults.monitoring_account_id))
    show("trading account", await _account_label(uow, defaults.trading_account_id))
    show("risk profile", defaults.default_risk_profile_id or "-- none --")
    show("size multiplier", defaults.default_size_multiplier)
    if changes:
        print("\n  Every channel that has not overridden these follows them from now on.")
        print("  Nothing was copied onto existing channels; the chain is resolved on read.")
    return 0


async def _add_one(uow: Any, client: Any, target: str) -> bool:
    try:
        found = await resolve(client, target)
    except AddChannelError as exc:
        print(f"\n  {target}: {exc.detail}")
        return False

    existing = await uow.channels.get_by_tg_chat_id(found.tg_chat_id)
    channel = existing or uow.channels.add(Channel(tg_chat_id=found.tg_chat_id))
    apply_to(channel, found)
    await uow.flush()

    print(f"\n  {'Updated' if existing else 'Added'}: {found.title}")
    show("id", channel.id)
    show("tg_chat_id", found.tg_chat_id)
    show("username", found.username or "-- private --")
    show("members", found.participants or "?")

    route = await uow.routing.resolve(channel.id)
    if isinstance(route, RouteDenial):
        print(f"    not routed yet: {route.detail}")
    else:
        account = await _account_label(uow, route.exchange_account_id)
        print(f"    -> {route.mode.value.upper()} -> {account}")
    return True


async def cmd_add(uow: Any, settings: Settings, args: argparse.Namespace) -> int:
    async with _client(settings) as client:
        targets = list(args.target)
        if args.all:
            targets = [str(bare_chat_id(int(entity.id))) for entity in await _dialogs(client)]
        if not targets:
            print("\n  Nothing to add. Pass a username or id, or --all.")
            return 1
        added = sum([await _add_one(uow, client, target) for target in targets])

    print(f"\n  {added} of {len(targets)} registered.")
    return 0 if added else 1


async def cmd_set(uow: Any, args: argparse.Namespace) -> int:
    channel = await uow.channels.get(args.channel_id)
    if channel is None:
        print(f"\n  No channel {args.channel_id}.")
        return 1

    if args.reset_mode:
        channel.mode = None
    elif args.mode:
        channel.mode = ChannelMode(args.mode)

    if args.account:
        account = await uow.accounts.get_by_label(args.account)
        if account is None:
            print(f"\n  No account labelled {args.account!r}.")
            return 1
        # Which slot the override lands in follows the mode the channel will
        # actually be in, so "point this channel at that account" does the
        # obvious thing rather than silently setting the other one.
        effective = channel.mode or (await uow.defaults.ensure(uow.owner_id)).default_channel_mode
        if effective is ChannelMode.TRADING:
            channel.trading_account_id = account.id
        else:
            channel.monitoring_account_id = account.id

    if args.reset_account:
        channel.monitoring_account_id = None
        channel.trading_account_id = None

    if args.enable is not None:
        channel.is_enabled = args.enable

    await uow.flush()
    route = await uow.routing.resolve(channel.id)
    name = (channel.username and f"@{channel.username}") or channel.title
    print(f"\n  [{channel.id}] {name}")
    if isinstance(route, RouteDenial):
        print(f"    NOT ROUTED: {route.detail}")
        return 0
    print(
        f"    -> {route.mode.value.upper()}"
        f"  ({'channel' if channel.mode is not None else INHERITED})"
        f"  account: {await _account_label(uow, route.exchange_account_id)}"
    )
    return 0


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings)
    async with open_database(settings) as (_engine, factory), factory() as uow:
        if args.command == "list":
            return await cmd_list(uow)
        if args.command == "available":
            return await cmd_available(uow, settings)
        if args.command == "defaults":
            return await cmd_defaults(uow, args)
        if args.command == "add":
            return await cmd_add(uow, settings, args)
        if args.command == "set":
            return await cmd_set(uow, args)
    return 1


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="channels and where each one's signals resolve to")
    sub.add_parser("available", help="what the account can read, and which are registered")

    defaults = sub.add_parser("defaults", help="show or change what new channels inherit")
    defaults.add_argument("--mode", choices=[m.value for m in ChannelMode])
    defaults.add_argument("--monitoring-account", help="account label for monitoring mode")
    defaults.add_argument("--trading-account", help="account label for trading mode")
    defaults.add_argument("--size-multiplier", type=float)

    add = sub.add_parser("add", help="add channels by @username, t.me link, or id")
    add.add_argument("target", nargs="*", default=[])
    add.add_argument("--all", action="store_true", help="register everything the account is in")

    setter = sub.add_parser("set", help="override one channel")
    setter.add_argument("channel_id", type=int)
    setter.add_argument("--mode", choices=[m.value for m in ChannelMode])
    setter.add_argument("--reset-mode", action="store_true", help="go back to inheriting")
    setter.add_argument("--account", help="account label for this channel's current mode")
    setter.add_argument("--reset-account", action="store_true")
    setter.add_argument(
        "--enable", type=lambda v: v.lower() in {"1", "true", "yes", "on"}, default=None
    )

    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
