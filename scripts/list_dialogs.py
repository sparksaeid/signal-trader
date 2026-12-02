"""List the channels and groups this account can read.

    uv run python scripts/list_dialogs.py
    uv run python scripts/list_dialogs.py --search signal
    uv run python scripts/list_dialogs.py --json > channels.json

Two jobs.

**Now:** picking which channels to trade is the last thing blocking phase 4, and
typing usernames from memory is how the wrong channel gets watched for a week.
This prints what the account actually sees, newest activity first.

**Later:** this is the shape of `GET /channels/dialogs`, which is what lets the
client *tap* a channel in the Mini App instead of typing its name. The private
ones are the whole point of using a userbot rather than a bot: a bot cannot be
added to someone else's private channel, but the account that is already a member
can read it. Those are marked below, because they are the ones that would
otherwise be impossible.

Reads nothing but the dialog list -- no message history, no contents.
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
from typing import Any

from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import Channel, Chat

from src.config.logging import force_utf8_stdio
from src.config.settings import get_settings
from src.net.http import telethon_proxy


def classify(entity: Any) -> str:
    if isinstance(entity, Channel):
        if entity.broadcast:
            return "channel"
        return "supergroup"
    if isinstance(entity, Chat):
        return "group"
    return "other"


def describe(entity: Any, when: dt.datetime | None) -> dict[str, Any]:
    username = getattr(entity, "username", None)
    return {
        # Telethon reports channels as a bare id; the -100 prefix is the form
        # every other Telegram surface uses, so store the one that matches.
        "tg_chat_id": entity.id,
        "title": getattr(entity, "title", None) or "",
        "username": username,
        "kind": classify(entity),
        "is_private": username is None,
        "participants": getattr(entity, "participants_count", None),
        "last_message_at": when.isoformat() if when else None,
    }


async def collect(limit: int, include_users: bool) -> list[dict[str, Any]]:
    settings = get_settings()
    if settings.telethon_session_string is None:
        raise SystemExit(
            "TELETHON_SESSION_STRING is not set.\nRun: uv run python scripts/login_telethon.py"
        )

    client = TelegramClient(
        StringSession(settings.telethon_session_string.get_secret_value()),
        settings.telegram_api_id,
        settings.telegram_api_hash.get_secret_value() if settings.telegram_api_hash else "",
        proxy=telethon_proxy(settings),
    )

    rows: list[dict[str, Any]] = []
    async with client:
        async for dialog in client.iter_dialogs(limit=limit):
            entity = dialog.entity
            kind = classify(entity)
            if kind == "other" and not include_users:
                continue
            rows.append(describe(entity, dialog.date))
    return rows


def render(rows: list[dict[str, Any]]) -> None:
    if not rows:
        print("\n  Nothing found. Is this the right account?")
        return

    print(f"\n  {len(rows)} conversations, most recently active first\n")
    print(f"  {'':3} {'kind':11} {'id':>15}  {'@username / private':26} title")
    print(f"  {'-' * 3} {'-' * 11} {'-' * 15}  {'-' * 26} {'-' * 30}")

    for index, row in enumerate(rows, start=1):
        handle = f"@{row['username']}" if row["username"] else "-- private --"
        title = row["title"][:44]
        print(f"  {index:>3} {row['kind']:11} {row['tg_chat_id']:>15}  {handle:26} {title}")

    private = sum(1 for row in rows if row["is_private"] and row["kind"] != "other")
    print(f"\n  {private} of them are private -- readable only because this account is a member.")
    print("\n  Tell me which of these carry signals, by number or by title.")
    print("  Roughly 200 recent messages from each is what the parser is built against.")


async def run(args: argparse.Namespace) -> int:
    rows = await collect(args.limit, args.include_users)

    if args.search:
        needle = args.search.casefold()
        rows = [
            row
            for row in rows
            if needle in row["title"].casefold() or needle in (row["username"] or "").casefold()
        ]

    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        render(rows)
    return 0


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=200, help="how many dialogs to walk")
    parser.add_argument("--search", help="filter by title or username")
    parser.add_argument("--include-users", action="store_true", help="also list one-to-one chats")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
