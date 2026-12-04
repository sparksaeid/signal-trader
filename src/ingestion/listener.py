"""The Telegram userbot that reads the channels.

**One catch-all handler, filtered in memory.** ``events.NewMessage()`` with no
``chats=`` argument, and a ``set[int]`` of watched ids consulted inside the
handler. The obvious alternative -- one handler per channel, or a ``chats=``
filter -- means adding a channel requires tearing every handler down and
re-registering. The reference project did that, and a channel added through its
bot was not watched until the next hourly refresh: up to an hour of signals
missed, with nothing logged.

**The handler does almost nothing.** It writes one row and puts an id on a
queue. No parsing, no network call, no model. Telegram delivers on a single
connection and a slow handler is backpressure on every other channel, so the
work belongs to a worker that can take as long as it needs.

**Delivery is at-least-once, and that is handled by the database rather than by
care.** ``raw_message`` has a unique constraint on
``(tg_chat_id, tg_message_id, edit_revision)`` and the insert is
``ON CONFLICT DO NOTHING``, so a reconnect that replays, a channel that reposts,
or two processes running at once cannot produce a second trade. The handler is
free to be careless because the constraint is not.

**``catch_up=False``, plus a staleness guard.** Without both, a process that was
down for a day comes back and replays yesterday's signals into a live account at
today's prices. A message older than the guard is still *recorded* -- so there
is a trail showing it arrived and why it was skipped -- but it is marked
``IGNORED`` and never parsed.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any

from telethon import TelegramClient, events
from telethon.sessions import StringSession

from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.repositories.ingestion import text_digest
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import RawMessageStatus
from src.ingestion.identity import bare_chat_id
from src.net.http import telethon_proxy

log = get_logger(__name__)

#: How often the watched-channel set is rebuilt from the database.
#:
#: Short, because it is the upper bound on "I enabled a channel and nothing
#: happened". Phase 7 adds an explicit refresh when the Mini App changes a
#: channel, at which point this becomes a safety net rather than the mechanism.
WATCH_REFRESH_SECONDS = 30

#: A message older than this when first seen is recorded but not parsed.
#:
#: Ten minutes is long enough to survive a restart or a reconnect, and short
#: enough that a signal whose entry has already moved is not acted on. The
#: staleness that matters for *trading* is checked again by the gates against
#: ``posted_at``; this is only about not replaying history.
MAX_MESSAGE_AGE_SECONDS = 600


class TelethonListener:
    """Reads watched channels and records what arrives. Nothing else."""

    def __init__(
        self,
        settings: Settings,
        uow_factory: UnitOfWorkFactory,
        queue: asyncio.Queue[int],
        *,
        session_string: str | None = None,
        refresh_seconds: int = WATCH_REFRESH_SECONDS,
        max_age_seconds: int = MAX_MESSAGE_AGE_SECONDS,
    ) -> None:
        self._settings = settings
        self._uow = uow_factory
        self._queue = queue
        self._refresh_seconds = refresh_seconds
        self._max_age = max_age_seconds
        #: The tenant's decrypted Telethon session. ``None`` falls back to the
        #: legacy single-owner setting, which the compatibility path still uses.
        self._session_string = session_string
        #: bare chat id -> channel row id. The whole filter, and the join.
        self._watched: dict[int, int] = {}
        self._client: TelegramClient | None = None
        #: Set once the client is connected and the watched set is loaded.
        #: The API uses it to wait for a listener that was started after the
        #: user connected Telegram, rather than answering "not running".
        self.ready = asyncio.Event()

    @property
    def client(self) -> TelegramClient | None:
        """The live client, for channel discovery from the API."""
        return self._client

    # ------------------------------------------------------------------ setup

    def _build_client(self) -> TelegramClient:
        session = self._session_string
        if session is None:
            configured = self._settings.telethon_session_string
            if configured is None:
                raise RuntimeError(
                    "No Telegram session is available for this tenant. "
                    "Connect an account from the Mini App."
                )
            session = configured.get_secret_value()
        if not self._settings.telegram_api_id or not self._settings.telegram_api_hash:
            raise RuntimeError("TELEGRAM_API_ID and TELEGRAM_API_HASH must be set")

        return TelegramClient(
            StringSession(session),
            self._settings.telegram_api_id,
            self._settings.telegram_api_hash.get_secret_value(),
            # Passed to the constructor so it survives every reconnect. The
            # reference re-created its client on reconnect and lost the proxy.
            proxy=telethon_proxy(self._settings),
            # Never replay history on connect: see the module docstring.
            catch_up=False,
        )

    async def refresh_watched(self) -> dict[int, int]:
        """Rebuild the filter from the database.

        Keyed on the *bare* id, because that is the only spelling both sides
        agree on -- see :mod:`src.ingestion.identity`.
        """
        async with self._uow.read_only() as uow:
            channels = await uow.channels.list_enabled()
            mapping = {bare_chat_id(channel.tg_chat_id): channel.id for channel in channels}

        if mapping != self._watched:
            log.info("ingest.watching", channels=len(mapping), ids=sorted(mapping))
        self._watched = mapping
        return mapping

    # ------------------------------------------------------------------ discovery

    async def list_dialogs(self, *, limit: int = 200) -> list[dict[str, Any]]:
        """Channels and groups this account can see.

        Read-only and bounded. The Mini App uses it to pick a channel; the code
        that actually watches one still goes through the database row.
        """
        if self._client is None:
            return []
        out: list[dict[str, Any]] = []
        async for dialog in self._client.iter_dialogs(limit=limit):
            entity = dialog.entity
            if not (getattr(entity, "broadcast", False) or getattr(entity, "megagroup", False)):
                continue
            out.append(self._entity_view(entity))
        return out

    async def resolve_channel(self, value: int | str) -> dict[str, Any]:
        """Resolve an id or username through this user's own account."""
        if self._client is None:
            raise RuntimeError("the Telegram client is not connected")
        entity = await self._client.get_entity(value)
        return self._entity_view(entity)

    @staticmethod
    def _entity_view(entity: Any) -> dict[str, Any]:
        username = getattr(entity, "username", None)
        broadcast = bool(getattr(entity, "broadcast", False))
        megagroup = bool(getattr(entity, "megagroup", False))
        kind = "channel" if broadcast else ("supergroup" if megagroup else "group")
        return {
            "tg_chat_id": int(entity.id),
            "title": getattr(entity, "title", None),
            "username": username,
            "kind": kind,
            "is_private": not bool(username),
            "access_hash": getattr(entity, "access_hash", None),
        }

    # ------------------------------------------------------------------- run

    async def run(self) -> None:
        """Connect, listen, and keep the watched set current until cancelled."""
        self._client = client = self._build_client()
        await client.start()

        me = await client.get_me()
        await self.refresh_watched()
        self.ready.set()
        log.info(
            "ingest.started",
            account=getattr(me, "username", None) or getattr(me, "id", None),
            watching=len(self._watched),
        )
        if not self._watched:
            # Not fatal, and worth saying loudly: a session authenticates an
            # account, it does not grant membership. An account in no channels
            # listens forever and hears nothing.
            log.warning("ingest.no_channels", hint="add channels, or enable them")

        client.add_event_handler(self._on_new_message, events.NewMessage())
        client.add_event_handler(self._on_edited, events.MessageEdited())

        async with asyncio.TaskGroup() as group:
            group.create_task(self._refresh_loop(), name="sst:ingest-refresh")
            group.create_task(client.run_until_disconnected(), name="sst:ingest-listen")

    async def _refresh_loop(self) -> None:
        while True:
            await asyncio.sleep(self._refresh_seconds)
            try:
                await self.refresh_watched()
            except Exception:
                # A failed refresh must not take the listener down; the previous
                # set stays in force and we try again.
                log.exception("ingest.refresh_failed")

    # -------------------------------------------------------------- handlers

    async def _on_new_message(self, event: Any) -> None:
        await self._record(event, edit_revision=0)

    async def _on_edited(self, event: Any) -> None:
        """An edit is a new row, not an update.

        Telegram edits in place; we do not. Keeping each revision means the
        parse history of a corrected signal stays visible, and it is the only
        way to answer "what did we act on" after the channel has changed the
        text. Which revision is *actioned* is the executor's decision in phase
        5, per the channel's ``on_edit`` setting.
        """
        await self._record(event, edit_revision=None)

    async def _record(self, event: Any, *, edit_revision: int | None) -> None:
        try:
            chat_id = bare_chat_id(int(event.chat_id))
        except (TypeError, ValueError):
            return

        channel_id = self._watched.get(chat_id)
        if channel_id is None:
            return  # not a channel we read; the common case, and free

        message = event.message
        text = getattr(message, "message", None) or ""
        posted_at = getattr(message, "date", None)
        status = self._status_for(posted_at)

        try:
            async with self._uow() as uow:
                if edit_revision is None:
                    latest = await uow.messages.latest_revision(
                        tg_chat_id=chat_id, tg_message_id=int(message.id)
                    )
                    if latest is not None and latest.text_sha256 == text_digest(text):
                        # Telegram sends an edit event for things that are not
                        # edits of the text -- reactions, a view counter, a
                        # button. Recorded as a revision, each one was parsed
                        # again and handed to the executor as a new signal:
                        # most of the "duplicate position" refusals in the
                        # owner's chat on 2026-09-14/15 were the same text a
                        # second time.
                        log.debug("ingest.edit_unchanged", chat_id=chat_id, message_id=message.id)
                        return
                revision = (
                    edit_revision
                    if edit_revision is not None
                    else await uow.messages.next_edit_revision(
                        tg_chat_id=chat_id, tg_message_id=int(message.id)
                    )
                )
                row = await uow.messages.record(
                    channel_id=channel_id,
                    tg_chat_id=chat_id,
                    tg_message_id=int(message.id),
                    text=text,
                    posted_at=posted_at,
                    edit_revision=revision,
                    grouped_id=getattr(message, "grouped_id", None),
                    reply_to_message_id=getattr(message, "reply_to_msg_id", None),
                    has_media=getattr(message, "media", None) is not None,
                    is_forward=getattr(message, "fwd_from", None) is not None,
                    forward_from=_forward_name(message),
                    status=status,
                )
        except Exception:
            log.exception("ingest.record_failed", chat_id=chat_id, message_id=message.id)
            return

        if row is None:
            log.debug("ingest.duplicate", chat_id=chat_id, message_id=message.id)
            return

        log.info(
            "ingest.recorded",
            channel_id=channel_id,
            message_id=message.id,
            revision=revision,
            status=status.value,
            chars=len(text),
            correlation_id=row.correlation_id,
        )

        if status is RawMessageStatus.RECEIVED:
            # The queue is a latency optimisation, not the contract: the worker
            # also polls, so an id lost to a restart is still picked up.
            self._queue.put_nowait(row.id)

    def _status_for(self, posted_at: dt.datetime | None) -> RawMessageStatus:
        if posted_at is None:
            return RawMessageStatus.RECEIVED
        age = (dt.datetime.now(dt.UTC) - posted_at).total_seconds()
        if age > self._max_age:
            log.warning("ingest.stale", age_seconds=int(age), limit=self._max_age)
            return RawMessageStatus.IGNORED
        return RawMessageStatus.RECEIVED

    # --------------------------------------------------------- the Mini App

    async def dialogs(self, limit: int = 300) -> list[Any]:
        """Every channel and group this account can read.

        The tap-to-add list, and the reason it is the primary route rather than
        typing a username: a private channel has no username to type, and the
        account already being a member is exactly what makes it readable.

        Served from the listener because the listener is what holds the
        session. A second client would mean a second connection on the same
        account, and Telegram treats concurrent sessions as something to
        notify the user about.
        """
        from telethon.tl.types import Channel as TgChannel
        from telethon.tl.types import Chat as TgChat

        client = self._client
        if client is None or not client.is_connected():
            raise RuntimeError("the Telegram listener is not connected")

        found: list[Any] = []
        async for dialog in client.iter_dialogs(limit=limit):
            if isinstance(dialog.entity, TgChannel | TgChat):
                found.append(dialog.entity)
        return found

    async def get_entity(self, target: str | int) -> Any:
        """Resolve one target, so this satisfies :class:`EntityResolver`.

        Which is what lets the API add a channel through exactly the code
        ``scripts/channels.py`` uses, rather than a second implementation of
        the same rules kept in step by hand.
        """
        client = self._client
        if client is None or not client.is_connected():
            raise RuntimeError("the Telegram listener is not connected")
        return await client.get_entity(target)

    async def stop(self) -> None:
        if self._client is not None and self._client.is_connected():
            await self._client.disconnect()


def _forward_name(message: Any) -> str | None:
    """Where a forward came from, best effort.

    Recorded rather than acted on: the corpus shows the flag has no
    classification value -- four of one channel's sixteen real signals were
    forwards, and so were a hundred subscriber testimonials.
    """
    forward = getattr(message, "fwd_from", None)
    if forward is None:
        return None
    name = getattr(forward, "from_name", None)
    if name:
        return str(name)[:256]
    from_id = getattr(forward, "from_id", None)
    return str(from_id)[:256] if from_id is not None else None


__all__ = ["MAX_MESSAGE_AGE_SECONDS", "WATCH_REFRESH_SECONDS", "TelethonListener"]
