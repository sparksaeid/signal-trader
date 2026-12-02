"""Run the ingestion pipeline for real, and show what it produced.

    uv run python scripts/ingest_smoke.py --backfill 5
    uv run python scripts/ingest_smoke.py --listen 300
    uv run python scripts/ingest_smoke.py --show

This is phase 4's exit criterion made runnable: a real message from a real
channel becomes a ``raw_message`` row, then a ``parsed_signal`` row, with the
correct numbers in it.

``--backfill`` is how to see that without waiting for a channel to post. It
pulls the most recent messages from each watched channel through the same
recording path the live handler uses -- same dedupe, same staleness rules -- and
lets the worker parse them. Because the staleness guard marks anything older
than ten minutes ``IGNORED``, backfilled messages are recorded and *not* parsed
by default -- except here: a backfill is the one time replaying old messages
is the entire point, and nothing downstream trades, so the guard is skipped
knowingly. It is skipped here and nowhere else.

``--listen`` runs the real listener. Post something in the test channel and
watch it arrive.

Nothing here trades. The pipeline stops at ``parsed_signal``; turning one into
an order is phase 5.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from typing import Any

from telethon import TelegramClient
from telethon.sessions import StringSession

from src.config.logging import configure_logging, force_utf8_stdio, get_logger
from src.config.settings import get_settings
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import RawMessageStatus
from src.domain.money import strip_exponent
from src.ingestion.identity import bare_chat_id, channel_form
from src.ingestion.listener import TelethonListener
from src.net.http import telethon_proxy
from src.parsing.extract import InMemoryBudget
from src.parsing.llm.openai_compat import build_fallback, build_provider
from src.parsing.worker import ParseWorker
from src.runtime.db import OwnerNotFoundError, open_database

log = get_logger(__name__)


def line(char: str = "-", width: int = 76) -> str:
    return "  " + char * width


async def backfill(
    settings: Any, uow_factory: UnitOfWorkFactory, queue: asyncio.Queue[int], per_channel: int
) -> int:
    """Record recent history through the same path the live handler uses."""
    client = TelegramClient(
        StringSession(settings.telethon_session_string.get_secret_value()),
        settings.telegram_api_id,
        settings.telegram_api_hash.get_secret_value(),
        proxy=telethon_proxy(settings),
    )

    async with uow_factory.read_only() as uow:
        watched = [
            (bare_chat_id(row.tg_chat_id), row.id, row.title or str(row.tg_chat_id))
            for row in await uow.channels.list_enabled()
        ]

    if not watched:
        print("  No enabled channels. Run: uv run python scripts/add_channel.py --list")
        return 0

    recorded = 0
    async with client:
        for bare, channel_id, title in watched:
            entity = await client.get_entity(channel_form(bare))
            print(f"\n  {title}")
            async for message in client.iter_messages(entity, limit=per_channel):
                text = message.message or ""
                async with uow_factory() as uow:
                    row = await uow.messages.record(
                        channel_id=channel_id,
                        tg_chat_id=bare,
                        tg_message_id=int(message.id),
                        text=text,
                        posted_at=message.date,
                        grouped_id=message.grouped_id,
                        reply_to_message_id=message.reply_to_msg_id,
                        has_media=message.media is not None,
                        is_forward=message.fwd_from is not None,
                        # Deliberately RECEIVED even though these are old: the
                        # point of a backfill is to parse them. The live handler
                        # applies the staleness guard; this bypasses it knowingly.
                        status=RawMessageStatus.RECEIVED,
                    )
                if row is None:
                    print(f"    {message.id:>8}  already recorded")
                    continue
                recorded += 1
                queue.put_nowait(row.id)
                preview = text.replace("\n", " / ")[:56] or "(no text)"
                print(f"    {message.id:>8}  {preview}")
    return recorded


async def drain(worker: ParseWorker, queue: asyncio.Queue[int], budget_seconds: float) -> None:
    """Parse everything queued, or give up after ``budget_seconds``.

    ``asyncio.timeout`` rather than a hand-rolled deadline check, which also
    cancels a parse already in flight instead of waiting for it to finish.
    """
    try:
        async with asyncio.timeout(budget_seconds):
            while not queue.empty():
                message_id = await queue.get()
                with contextlib.suppress(Exception):
                    await worker.parse_one(message_id)
    except TimeoutError:
        print(f"\n  Gave up after {budget_seconds:.0f}s with {queue.qsize()} left in the queue.")


async def show(uow_factory: UnitOfWorkFactory, limit: int) -> None:
    """Print the parsed signals, newest first."""
    async with uow_factory.read_only() as uow:
        channels = {
            row.id: (row.title or str(row.tg_chat_id)) for row in await uow.channels.list_all()
        }
        messages = list(await uow.messages.list_all())
        rows = []
        for raw in sorted(messages, key=lambda r: r.id, reverse=True)[: limit * 4]:
            parsed = await uow.signals.get_for_raw_message(raw.id)
            if parsed is None:
                continue
            targets = await uow.signals.targets(parsed.id)
            rows.append(
                {
                    "channel": channels.get(raw.channel_id, "?"),
                    "message_id": raw.tg_message_id,
                    "status": raw.status.value,
                    "type": parsed.signal_type.value,
                    "symbol": parsed.symbol_canonical or parsed.symbol_raw or "-",
                    "side": parsed.side.value if parsed.side else "-",
                    "stop": strip_exponent(parsed.stop_loss) if parsed.stop_loss else None,
                    "lev": parsed.leverage_hint,
                    "reject": parsed.reject_reason,
                    "parser": parsed.parser.value,
                    "ms": parsed.llm_latency_ms,
                    "entries": [
                        str(strip_exponent(t.price)) for t in targets if t.kind.value == "entry"
                    ],
                    "tps": [str(strip_exponent(t.price)) for t in targets if t.kind.value == "tp"],
                }
            )

    if not rows:
        print("\n  No parsed signals yet.")
        return

    print(f"\n{line('=')}")
    print("  PARSED SIGNALS")
    print(line("="))
    for row in rows[:limit]:
        mark = "OK " if row["status"] == "parsed" else "   "
        print(f"\n  {mark}{row['channel'][:28]:30} msg {row['message_id']}")
        if row["status"] == "parsed":
            print(f"       {row['symbol']}  {row['side']}  stop {row['stop']}  lev {row['lev']}")
            print(f"       entries {row['entries']}   targets {row['tps']}")
        else:
            print(f"       {row['type']}  {row['reject'] or ''}")
        print(f"       via {row['parser']}" + (f", {row['ms']} ms" if row["ms"] else ""))

    tradable = sum(1 for r in rows if r["status"] == "parsed")
    print(f"\n  {tradable} of {len(rows)} parsed messages are tradable entry signals.")


async def counts(uow_factory: UnitOfWorkFactory) -> None:
    # Counted inside the session. Reading `row.status` after the transaction
    # closed raises DetachedInstanceError, which is a confusing way to fail at
    # printing a total -- and easy to write twice, as it was here.
    by_status: dict[str, int] = {}
    total = 0
    async with uow_factory.read_only() as uow:
        for row in await uow.messages.list_all():
            total += 1
            key = row.status.value
            by_status[key] = by_status.get(key, 0) + 1
    print(
        f"\n  {total} raw messages: " + ", ".join(f"{v} {k}" for k, v in sorted(by_status.items()))
    )


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings)

    if settings.telethon_session_string is None:
        print("TELETHON_SESSION_STRING is not set. Run: uv run python scripts/login_telethon.py")
        return 1

    try:
        async with open_database(settings) as (_engine, uow_factory):
            queue: asyncio.Queue[int] = asyncio.Queue(maxsize=1000)
            provider = build_provider(settings)
            fallback = build_fallback(settings)
            worker = ParseWorker(
                uow_factory,
                queue,
                provider=provider,
                fallback=fallback,
                budget=InMemoryBudget(settings.llm.daily_call_limit),
            )
            print(f"\n  model: {provider.model}   fallback: {fallback.model if fallback else '-'}")

            try:
                if args.backfill:
                    print(f"\n  Recording the last {args.backfill} messages per channel")
                    recorded = await backfill(settings, uow_factory, queue, args.backfill)
                    print(f"\n  {recorded} new rows. Parsing them now (this calls the model).")
                    await drain(worker, queue, budget_seconds=args.parse_timeout)

                if args.listen:
                    listener = TelethonListener(settings, uow_factory, queue)
                    print(f"\n  Listening for {args.listen}s. Post in a watched channel.")
                    async with asyncio.TaskGroup() as group:
                        group.create_task(_bounded(listener.run(), args.listen))
                        group.create_task(_bounded(worker.run(), args.listen))

                await counts(uow_factory)
                if args.show or args.backfill or args.listen:
                    await show(uow_factory, args.show or 10)
            finally:
                await provider.aclose()
                if fallback is not None:
                    await fallback.aclose()
    except OwnerNotFoundError as exc:
        print(f"\n  {exc}")
        return 1
    return 0


async def _bounded(coro: Any, seconds: float) -> None:
    """Run something that never returns, for a fixed time, then stop it."""
    task = asyncio.create_task(coro)
    await asyncio.sleep(seconds)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--backfill",
        type=int,
        default=0,
        help="record N recent messages per channel and parse them",
    )
    parser.add_argument("--listen", type=int, default=0, help="run the live listener for N seconds")
    parser.add_argument(
        "--show", type=int, nargs="?", const=10, default=0, help="print the last N parsed signals"
    )
    parser.add_argument(
        "--parse-timeout", type=float, default=300.0, help="seconds to spend parsing a backfill"
    )
    args = parser.parse_args()
    if not any([args.backfill, args.listen, args.show]):
        parser.print_help()
        return 1
    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
