"""Export recent channel history to a JSONL corpus the parser is built against.

    uv run python scripts/export_corpus.py --all --limit 300
    uv run python scripts/export_corpus.py --chat cryptosdo --chat -1002491756266

Writes ``corpus/<username-or-id>.jsonl``, one message per line.

Why this exists as a *script* and not a one-off: the parser's regex packs are
only as good as the formats they were written against, and formats are a
property of each channel, not of crypto signalling in general. When a new
channel is added, or an old one changes its layout, the honest move is to
re-export and re-measure rather than to guess. It is also the thing the client
can run themselves on a channel we have no account in.

**Text only.** Media is recorded as a flag, never downloaded -- a signal that
only exists as a picture is a signal this system cannot trade, and knowing how
often that happens is itself a measurement.

Telegram rate-limits history reads; Telethon handles the FloodWait sleep, so a
few hundred messages per channel takes a moment and is not stuck.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys
from typing import Any

from telethon import TelegramClient
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from telethon.tl.types import Channel, Chat

from src.config.logging import force_utf8_stdio
from src.config.settings import get_settings
from src.net.http import telethon_proxy

DEFAULT_LIMIT = 300


def slug(entity: Any) -> str:
    """A filename that survives a Persian title and a private channel."""
    username = getattr(entity, "username", None)
    if username:
        return str(username)
    return f"id{entity.id}"


def row(message: Any) -> dict[str, Any]:
    """One corpus line.

    ``text`` is what Telethon calls ``message.message`` -- the raw text without
    entity formatting applied. Bold and code spans are *lost* here on purpose:
    the live listener sees the same field, so building the parser against
    anything richer would be building it against input it will never get.
    """
    return {
        "id": message.id,
        "date": message.date.isoformat() if message.date else None,
        "text": message.message or "",
        "has_media": message.media is not None,
        "grouped_id": message.grouped_id,
        "reply_to": message.reply_to_msg_id,
        "is_forward": message.fwd_from is not None,
        "views": getattr(message, "views", None),
        "edit_date": message.edit_date.isoformat() if message.edit_date else None,
    }


async def export_one(client: TelegramClient, target: Any, limit: int, out_dir: pathlib.Path) -> int:
    entity = await client.get_entity(target)
    name = slug(entity)
    title = getattr(entity, "title", None) or name
    path = out_dir / f"{name}.jsonl"

    written = 0
    with_text = 0
    with path.open("w", encoding="utf-8") as handle:
        try:
            async for message in client.iter_messages(entity, limit=limit):
                record = row(message)
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                written += 1
                if record["text"].strip():
                    with_text += 1
        except FloodWaitError as exc:
            print(f"  rate limited after {written}; Telegram asked for {exc.seconds}s")

    media_only = written - with_text
    print(f"  {title}")
    print(f"    -> {path.name}: {written} messages, {with_text} with text, {media_only} media-only")
    return written


async def collect_targets(client: TelegramClient) -> list[Any]:
    targets = []
    async for dialog in client.iter_dialogs(limit=300):
        entity = dialog.entity
        if isinstance(entity, Channel | Chat):
            targets.append(entity)
    return targets


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    if settings.telethon_session_string is None:
        print("TELETHON_SESSION_STRING is not set. Run: uv run python scripts/login_telethon.py")
        return 1

    out_dir = pathlib.Path(args.out)

    client = TelegramClient(
        StringSession(settings.telethon_session_string.get_secret_value()),
        settings.telegram_api_id,
        settings.telegram_api_hash.get_secret_value() if settings.telegram_api_hash else "",
        proxy=telethon_proxy(settings),
    )

    total = 0
    async with client:
        if args.all:
            targets: list[Any] = await collect_targets(client)
        else:
            targets = [int(c) if c.lstrip("-").isdigit() else c for c in args.chat]

        if not targets:
            print("Nothing to export. Pass --chat, or --all to sweep every channel.")
            return 1

        print(f"\nExporting up to {args.limit} messages from {len(targets)} chats\n")
        for target in targets:
            try:
                total += await export_one(client, target, args.limit, out_dir)
            except (ValueError, TypeError) as exc:
                print(f"  could not resolve {target!r}: {exc}")

    print(f"\n  {total} messages in {out_dir}/")
    return 0


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--chat", action="append", default=[], help="username or numeric chat id")
    parser.add_argument(
        "--all", action="store_true", help="every channel and group this account is in"
    )
    parser.add_argument(
        "--limit", type=int, default=DEFAULT_LIMIT, help=f"per chat (default {DEFAULT_LIMIT})"
    )
    parser.add_argument("--out", default="corpus", help="output directory (default: corpus)")
    args = parser.parse_args()
    # Created here rather than inside the coroutine: mkdir is blocking
    # filesystem I/O, and this project's test suite fails any blocking call made
    # on the event loop (blockbuster). Scripts are held to the same rule.
    pathlib.Path(args.out).mkdir(parents=True, exist_ok=True)
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
