"""Look at the notification queue, and put failed messages back on it.

    uv run python scripts/outbox.py                  # what is in there?
    uv run python scripts/outbox.py --show 3         # render the next three
    uv run python scripts/outbox.py --retry-dead     # queue them again
    uv run python scripts/outbox.py --retry-dead --kind position_closed

A notification that cannot be delivered is parked at ``dead`` rather than
retried forever, because the failures that get it there -- the bot was blocked,
the chat does not exist -- are ones no amount of retrying fixes. That is right,
and it leaves a gap: once a person *has* fixed it, nothing puts the messages
back.

The common case is the one this script was written for. Telegram refuses to let
a bot open a conversation, so every notification fails with "chat not found"
until the owner has pressed Start on the bot once. Everything about that looks
like a broken system and none of it is; the fix is one tap and then this
command.

Nothing here sends. It queues, and the running process delivers -- so there is
one delivery path and one place that knows about rate limits.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from sqlalchemy import select

from src.config.logging import configure_logging
from src.config.settings import get_settings
from src.db.base import utcnow
from src.db.models.ops import NotificationOutbox
from src.db.models.owner import Owner
from src.db.session import create_engine, create_session_factory
from src.domain.enums import Language, OutboxStatus
from src.notifications.render import Renderer

STATUS_ORDER = (OutboxStatus.PENDING, OutboxStatus.FAILED, OutboxStatus.DEAD, OutboxStatus.SENT)


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    configure_logging(settings)
    renderer = Renderer.load(timezone=settings.timezone)

    engine = create_engine(settings)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            owner = (await session.execute(select(Owner).order_by(Owner.id))).scalars().first()
            if owner is None:
                print("\n  No owner row. Nothing has been queued.")
                return 1
            language = Language(owner.language)

            rows = list(
                (
                    await session.execute(
                        select(NotificationOutbox)
                        .where(NotificationOutbox.owner_id == owner.id)
                        .order_by(NotificationOutbox.id)
                    )
                )
                .scalars()
                .all()
            )

            counts: dict[OutboxStatus, int] = {}
            for row in rows:
                counts[row.status] = counts.get(row.status, 0) + 1
            print(f"\n  {len(rows)} notification(s) for owner {owner.telegram_user_id}\n")
            for status in STATUS_ORDER:
                if counts.get(status):
                    print(f"    {status.value:10} {counts[status]}")

            dead = [row for row in rows if row.status is OutboxStatus.DEAD]
            if dead:
                print("\n  Given up on:")
                for row in dead:
                    print(f"    #{row.id:<4} {row.kind.value:22} {row.last_error}")
                if any("chat not found" in (row.last_error or "") for row in dead):
                    print(
                        "\n  'chat not found' almost always means the owner has never pressed\n"
                        "  Start on the bot. Telegram does not let a bot open a conversation.\n"
                        "  Press Start, then run this again with --retry-dead."
                    )

            if args.show:
                undelivered = [
                    row
                    for row in rows
                    if row.status in (OutboxStatus.PENDING, OutboxStatus.FAILED, OutboxStatus.DEAD)
                ]
                for row in undelivered[: args.show]:
                    print(f"\n  --- #{row.id} {row.kind.value} ---")
                    print(
                        renderer.notification(
                            row.kind, dict(row.payload or {}), language=language
                        ).text
                    )

            if args.retry_dead:
                chosen = [row for row in dead if not args.kind or row.kind.value == args.kind]
                for row in chosen:
                    row.status = OutboxStatus.PENDING
                    row.attempts = 0
                    row.last_error = None
                    row.next_attempt_at = utcnow()
                await session.commit()
                print(f"\n  Queued {len(chosen)} again. The running process delivers them.")
                if chosen and not args.kind:
                    print("  Start the app if it is not running:  uv run sst")
    finally:
        await engine.dispose()
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--show", type=int, metavar="N", default=0, help="render the next N undelivered messages"
    )
    parser.add_argument(
        "--retry-dead", action="store_true", help="put given-up messages back on the queue"
    )
    parser.add_argument("--kind", help="limit --retry-dead to one notification kind")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
