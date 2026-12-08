"""The worker that reads recorded messages and writes what they said.

Sits between the listener and, in phase 5, the executor. It does the slow work
the handler refuses to: the model call, the symbol resolution, the write.

**Queue for latency, polling for durability.** The listener pushes ids onto a
queue so a signal is parsed within milliseconds of arriving. But a queue lives
in memory, and a process that restarts between the insert and the parse would
drop the message silently. So the worker also polls for
``status = 'received'`` rows, and that poll -- not the queue -- is the
contract. The queue is an optimisation that can be lost without losing a signal.

Both paths **claim** the row first -- a conditional ``RECEIVED -> PARSING``
update -- so the two cannot both process it. Only the poll path did that
originally, and the result was visible in production: the same message parsed
twice, 65 ms apart, spending two model calls for one signal.

**One parse per message, replaced rather than accumulated.** ``parsed_signal``
is unique on ``raw_message_id``, so "what did we think this message said" always
has exactly one answer. Re-parsing after a prompt change overwrites; it does not
append an alternative for someone to choose between later.

**Parsing is not acting.** Nothing here places an order, and a complete signal
is written with ``status = 'parsed'`` and left there. Whether it becomes a trade
is phase 5's decision, made by the executor holding the daily-stat lock. Keeping
that boundary means this worker can be run against a live account with no risk
of it doing anything.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import time
from typing import Protocol

from src.config.logging import get_logger
from src.db.models.message import RawMessage
from src.db.models.signal import ParsedSignal, SignalTarget
from src.db.uow import UnitOfWork, UnitOfWorkFactory
from src.domain.enums import (
    EntryOrderType,
    Language,
    NotificationKind,
    RawMessageStatus,
    SignalType,
    TargetKind,
)
from src.exchanges.symbols import to_canonical
from src.parsing import reasons
from src.parsing.extract import CallBudget, read_message
from src.parsing.llm.port import LLMProvider
from src.parsing.models import Extraction


class LiveHub(Protocol):
    """The one thing this worker needs from the API's event hub.

    A Protocol rather than an import of :class:`src.api.hub.Hub`: parsing sits
    below the API and must not depend on it. The hub happens to satisfy this,
    and so does a list in a test.
    """

    def publish(
        self, type_: str, data: dict[str, object] | None = None, *, owner_id: int = 0
    ) -> object: ...


log = get_logger(__name__)

#: How long to wait on the queue before falling back to a poll.
QUEUE_TIMEOUT_SECONDS = 2.0

#: How many rows one poll claims. Small: a batch is held in a single
#: transaction, and a long transaction holding ``FOR UPDATE`` locks while the
#: model is called is a good way to make a slow provider look like a database
#: problem.
POLL_BATCH = 5

#: A provider outage is not a verdict on the message. Retry failed rows for this
#: long (wall clock, from receipt), once a minute. The window is the signal's
#: own useful life: re-reading a 3 a.m. gold call at noon buys a stale trade.
RETRY_FAILED_SECONDS = 60.0
FAILED_RETRY_WINDOW = dt.timedelta(minutes=30)


class ParseWorker:
    """Turns ``raw_message`` rows into ``parsed_signal`` rows. Nothing else."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        queue: asyncio.Queue[int],
        *,
        provider: LLMProvider | None = None,
        fallback: LLMProvider | None = None,
        budget: CallBudget | None = None,
        queue_timeout: float = QUEUE_TIMEOUT_SECONDS,
        outbound: asyncio.Queue[int] | None = None,
        hub: LiveHub | None = None,
    ) -> None:
        self._uow = uow_factory
        self._queue = queue
        self._provider = provider
        self._fallback = fallback
        self._budget = budget
        self._queue_timeout = queue_timeout
        #: Where a completed parse is handed to the execution worker. Optional,
        #: and the handoff is an *optimisation* in exactly the way this
        #: worker's own inbound queue is: the executor also polls, so a signal
        #: dropped here is acted on a second later rather than lost. Without an
        #: outbound queue -- the corpus harness, the parser report -- parsing
        #: still runs and simply trades nothing, which is what those callers
        #: want.
        self._outbound = outbound
        #: The live hub, so the Mini App's signal list updates by itself.
        #:
        #: **Without this the screen was not live at all.** The only websocket
        #: events this system emits come from *notifications*, and the one for a
        #: newly parsed signal -- ``SIGNAL_RECEIVED`` -- is declared, labelled,
        #: given an emoji, and never sent by anything. So a signal arriving
        #: produced no event, nothing invalidated the query, and the owner had
        #: to close the panel and reopen it to see what had come in, on a screen
        #: whose header says "live".
        #:
        #: Published straight to the hub rather than fixed by emitting the
        #: notification, because those are different jobs: a notification is a
        #: message to a person, and turning every parsed message into one would
        #: put a Telegram alert on the owner's phone for every post in every
        #: channel they watch. This says only "the signal list changed", which
        #: is all the client needs to ask again.
        self._hub = hub
        #: Throttle for the failed-row requeue; kept in memory because a restart
        #: sweeps anyway.
        self._last_retry = 0.0

    async def run(self) -> None:
        """Drain the queue, and sweep for anything it missed, until cancelled."""
        log.info(
            "parse.worker_started",
            model=self._provider.model if self._provider else None,
            fallback=self._fallback.model if self._fallback else None,
        )
        while True:
            message_id: int | None = None
            with contextlib.suppress(TimeoutError):
                message_id = await asyncio.wait_for(self._queue.get(), timeout=self._queue_timeout)

            if message_id is not None:
                # Claim it even though it arrived by queue. The poll path may
                # already have taken this row; without the check it gets parsed
                # twice and the second model call buys nothing.
                if await self._claim_one(message_id):
                    await self._safely(message_id)
                continue

            # Nothing queued: sweep. This is the path that survives a restart.
            await self._maybe_retry_failed()
            for claimed in await self._claim():
                await self._safely(claimed)

    async def _maybe_retry_failed(self) -> None:
        """Requeue recent provider failures, at most once a minute.

        ``FAILED`` rows are the ones the worker could not read because the model
        was unreachable -- not the ones it read and refused. Without this they
        were stuck forever: the poller claims only ``RECEIVED``, so a complete
        signal that arrived during a 503 never reached the executor.
        """
        now = time.monotonic()
        if now - self._last_retry < RETRY_FAILED_SECONDS:
            return
        self._last_retry = now
        since = dt.datetime.now(dt.UTC) - FAILED_RETRY_WINDOW
        async with self._uow() as uow:
            count = await uow.messages.requeue_failed(since=since)
        if count:
            log.info("parse.retry_failed", count=count, since=since.isoformat())

    async def _claim_one(self, message_id: int) -> bool:
        """Win the right to parse one specific row, or let it go."""
        async with self._uow() as uow:
            won = await uow.messages.claim_one(message_id)
        if not won:
            log.debug("parse.already_claimed", raw_message_id=message_id)
        return won

    async def _claim(self) -> list[int]:
        """Take the next batch of unparsed messages, marking them in progress.

        The status flips to ``parsing`` inside this transaction, so a second
        worker -- or this one after a restart -- does not pick the same row up.
        """
        async with self._uow() as uow:
            rows = await uow.messages.claim_pending(limit=POLL_BATCH)
            return [row.id for row in rows]

    async def _safely(self, message_id: int) -> None:
        try:
            await self.parse_one(message_id)
        except Exception:
            # A parse failure must never take the worker down: the next message
            # may be perfectly readable, and a dead worker is a silent one.
            log.exception("parse.failed", raw_message_id=message_id)
            with contextlib.suppress(Exception):
                async with self._uow() as uow:
                    row = await uow.messages.get(message_id)
                    if row is not None:
                        row.status = RawMessageStatus.FAILED

    async def parse_one(self, message_id: int) -> Extraction | None:
        """Read one message and record the result. Returns ``None`` if it is gone."""
        async with self._uow.read_only() as uow:
            raw = await uow.messages.get(message_id)
            if raw is None:
                return None
            text = raw.text_body or ""
            channel_id = raw.channel_id
            correlation_id = raw.correlation_id
            hints = await self._hints_for(uow, channel_id)
            context = await self._context_for(uow, raw)

        found = await read_message(
            text,
            provider=self._provider,
            fallback=self._fallback,
            budget=self._budget,
            examples=hints,
            context=context,
        )

        async with self._uow() as uow:
            raw = await uow.messages.get(message_id)
            if raw is None:
                return found
            signal_id = await self._persist(uow, message_id, found)
            raw.status = self._status_for(found)
            await self._notify_rejection(uow, signal_id, found)

        if signal_id is not None and found.complete:
            self._hand_off(signal_id)

        # Every parse, not only the tradable ones. A message the model refused
        # still becomes a row on the signals screen -- with the reason it was
        # refused, which is half of what that screen is for -- so the list has
        # changed either way and the client should ask again.
        if signal_id is not None:
            self._announce(signal_id, message_id)

        log.info(
            "parse.done",
            raw_message_id=message_id,
            correlation_id=correlation_id,
            parser=found.parser.value,
            complete=found.complete,
            symbol=found.symbol_raw,
            side=found.side.value if found.side else None,
            rejection=found.rejection.code if found.rejection else None,
            latency_ms=found.usage.latency_ms if found.usage else None,
        )
        return found

    async def _hints_for(self, uow: UnitOfWork, channel_id: int) -> list[str] | None:
        """Channel-specific sample messages, if the owner configured any.

        Read from ``channel.parser_hints`` and passed to the prompt as *data*.
        A channel whose layout is unusual can be taught without touching code.
        """
        channel = await uow.channels.get(channel_id)
        if channel is None:
            return None
        examples = (channel.parser_hints or {}).get("examples")
        if isinstance(examples, list):
            return [str(item) for item in examples if isinstance(item, str)][:4]
        return None

    async def _context_for(self, uow: UnitOfWork, raw: RawMessage) -> list[str] | None:
        """Earlier posts this one may be continuing, or ``None``.

        Channels split one signal across posts. "EGLD | 5.159 | Long | enter,
        I'll send the levels" and then, a minute later, "Entry 2 | 5.018 | Tp
        ... | Sl 4.866" with no coin in it; "AKE | Limit 0.0174" and then a reply
        with the targets and the stop. Read alone, the second post has no coin
        or no entry, and the first has no stop -- so neither was ever traded.

        Two sources, both narrow on purpose:

        * **the post this one replies to**, and earlier replies to it -- unless
          that post was already a complete signal, in which case a reply is a
          follow-up (a result, a stop move, "enter now") and reading it with the
          signal would only produce the signal a second time;
        * otherwise **the channel's latest incomplete signal**, if one was
          posted in the last :data:`CONTEXT_WINDOW` -- a heads-up still waiting
          for its numbers.

        Both within :data:`CONTEXT_WINDOW` of this post: an entry "now" that
        was called twenty minutes ago is not a price anybody meant.
        """
        since = (raw.posted_at or raw.received_at) - CONTEXT_WINDOW

        if raw.reply_to_message_id is not None:
            root = await uow.messages.latest_revision(
                tg_chat_id=raw.tg_chat_id, tg_message_id=int(raw.reply_to_message_id)
            )
            if root is None or root.channel_id != raw.channel_id or not root.text_body:
                return None
            if (root.posted_at or root.received_at) < since:
                return None
            if await self._is_complete(uow, root):
                return None
            siblings = await uow.messages.replies_before(
                tg_chat_id=raw.tg_chat_id,
                reply_to=int(raw.reply_to_message_id),
                before_message_id=int(raw.tg_message_id),
            )
            return [root.text_body, *(row.text_body for row in siblings if row.text_body)]

        for earlier in await uow.messages.earlier_in_channel(
            channel_id=raw.channel_id, before_message_id=int(raw.tg_message_id), since=since
        ):
            parses = await uow.signals.parses_of_message(
                tg_chat_id=earlier.tg_chat_id, tg_message_id=int(earlier.tg_message_id)
            )
            if not parses or not earlier.text_body:
                continue
            latest = parses[-1]
            if latest.signal_type is SignalType.OPEN and latest.reject_reason in _INCOMPLETE:
                return [earlier.text_body]
        return None

    @staticmethod
    async def _is_complete(uow: UnitOfWork, message: RawMessage) -> bool:
        parses = await uow.signals.parses_of_message(
            tg_chat_id=message.tg_chat_id, tg_message_id=int(message.tg_message_id)
        )
        return any(
            parse.signal_type is SignalType.OPEN and parse.reject_reason is None for parse in parses
        )

    def _announce(self, parsed_signal_id: int, raw_message_id: int) -> None:
        """Tell the live hub the signal list changed. Never fails a parse.

        The payload is deliberately thin: an id and nothing to render from. The
        client invalidates its query and asks the server, which is the same rule
        the rest of the socket follows -- the event says *that* something
        changed, the server says what. Sending the parsed numbers here would put
        a second, staler copy of them on the wire.
        """
        if self._hub is None:
            return
        try:
            self._hub.publish(
                "signal.parsed",
                {"parsed_signal_id": parsed_signal_id, "raw_message_id": raw_message_id},
                owner_id=getattr(self._uow, "owner_id", 0) or 0,
            )
        except Exception as exc:  # pragma: no cover - a hub that raises is a bug in the hub
            log.warning("parse.announce_failed", parsed_signal_id=parsed_signal_id, error=str(exc))

    @staticmethod
    async def _notify_rejection(
        uow: UnitOfWork, parsed_signal_id: int | None, found: Extraction
    ) -> None:
        """Tell the owner's phone when a message that looked like a signal was refused.

        These refusals used to be the quietest rows in the system: the reason
        landed on the signal row, the Mini App's list updated, and the owner's
        Telegram said nothing. The client tests by posting into a channel and
        watching the chat -- a refusal nobody hears is reported as "the channel
        does not work". Infrastructure failures stay silent; the owner cannot
        fix their message by resending, and the daily summary and alarms cover
        an outage. ``prefiltered`` never reaches here: those parses are not
        classified as open signals.
        """
        rejection = found.rejection
        if (
            parsed_signal_id is None
            or rejection is None
            or found.signal_type is not SignalType.OPEN
            or rejection.code in _INFRASTRUCTURE_FAILURES
            or rejection.code in reasons.OURS
        ):
            return
        try:
            reject_code = reasons.RejectCode(rejection.code)
        except ValueError:
            return
        words: dict[Language, str] = reasons.LABELS.get(reject_code) or {}
        await uow.outbox.enqueue(
            kind=NotificationKind.SIGNAL_REJECTED,
            payload={
                "parsed_signal_id": parsed_signal_id,
                "symbol": found.symbol_raw or "",
                "side": found.side.value if found.side else "",
                "code": str(rejection.code),
                "message_fa": words.get(Language.FA, str(rejection.code)),
                "message_en": words.get(Language.EN, str(rejection.code)),
                "detail": rejection.detail,
            },
            dedupe_key=f"rejected:{parsed_signal_id}",
        )

    def _hand_off(self, parsed_signal_id: int) -> None:
        """Nudge the executor. Never blocks, and never fails a parse.

        A full queue means execution is far enough behind that the newest id is
        the one worth dropping -- and dropping it costs a second, because the
        executor's own poll is the contract and this is the shortcut.
        """
        if self._outbound is None:
            return
        try:
            self._outbound.put_nowait(parsed_signal_id)
        except asyncio.QueueFull:  # pragma: no cover - requires a stalled executor
            log.warning("parse.execution_queue_full", parsed_signal_id=parsed_signal_id)

    async def _persist(self, uow: UnitOfWork, message_id: int, found: Extraction) -> int | None:
        """Write the parse, replacing any earlier one for this message.

        Returns the new signal's id, which is the handle the execution worker
        needs and the only thing a caller downstream ever wants from here.
        """
        existing = await uow.signals.get_for_raw_message(message_id)
        if existing is not None:
            # Cascade removes its targets; a replacement must not inherit the
            # take-profit rows of a previous interpretation.
            await uow.signals.delete(existing)
            await uow.session.flush()

        canonical = to_canonical(found.symbol_raw) if found.symbol_raw else None
        usage = found.usage

        signal = uow.signals.add(
            ParsedSignal(
                raw_message_id=message_id,
                signal_type=found.signal_type,
                symbol_raw=found.symbol_raw,
                symbol_canonical=canonical,
                side=found.side,
                stop_loss=found.stop_loss,
                leverage_hint=found.leverage,
                entry_type=(
                    found.order_type
                    if found.order_type in (EntryOrderType.MARKET, EntryOrderType.LIMIT)
                    else None
                ),
                confidence=found.confidence,
                language=found.language,
                reject_reason=self._reject_reason(found),
                parser=found.parser,
                parser_version=found.parser_version,
                llm_model=usage.model if usage else None,
                llm_latency_ms=usage.latency_ms if usage else None,
                llm_input_tokens=usage.input_tokens if usage else None,
                llm_output_tokens=usage.output_tokens if usage else None,
                llm_cost_usd=usage.cost_usd if usage else None,
                raw_json=found.raw_payload,
                notes="\n".join(found.notes) or None,
            )
        )
        await uow.session.flush()  # assign the id the targets hang off

        targets = [
            SignalTarget(
                parsed_signal_id=signal.id,
                kind=TargetKind.ENTRY,
                seq=index,
                price=zone.price,
                price_hi=zone.price_hi,
            )
            for index, zone in enumerate(found.entries, start=1)
        ]
        targets += [
            SignalTarget(
                parsed_signal_id=signal.id,
                kind=TargetKind.TP,
                seq=index,
                price=price,
            )
            for index, price in enumerate(found.take_profits, start=1)
        ]
        if targets:
            await uow.targets.add_all(targets)

        if found.symbol_raw and canonical is None:
            # Worth its own line: the message parsed cleanly and the coin is not
            # one we can name. Usually a ticker the venue does not list, which
            # the gates would deny anyway -- but a run of these means the symbol
            # resolver needs an alias, not that the channel got worse.
            log.warning(
                "parse.symbol_unresolved", raw_message_id=message_id, symbol=found.symbol_raw
            )

        return int(signal.id)

    @staticmethod
    def _reject_reason(found: Extraction) -> str | None:
        return found.rejection.code[:128] if found.rejection else None

    @staticmethod
    def _status_for(found: Extraction) -> RawMessageStatus:
        """``parsed`` when we understood it, ``ignored`` when it was not a signal.

        The distinction is for the operator, not the machine: ``ignored`` means
        "read, and correctly not a signal", which is the overwhelming majority
        of traffic in these channels and should not look like a backlog.
        """
        if found.complete:
            return RawMessageStatus.PARSED
        if found.rejection is not None and found.rejection.code in _INFRASTRUCTURE_FAILURES:
            # Not the message's fault, and it should be retried when the
            # provider comes back rather than filed as understood.
            return RawMessageStatus.FAILED
        return RawMessageStatus.IGNORED


#: A signal that is only missing its numbers -- the heads-up a later post
#: completes. Contradictory numbers are not in here: those are a finished
#: message that is wrong, not an unfinished one.
_INCOMPLETE = frozenset({"no_stop", "no_entry", "no_side", "no_symbol"})

#: How far back a post may be and still be read as the start of this one.
CONTEXT_WINDOW = dt.timedelta(minutes=15)

#: Rejections that mean *we* failed, not that the message was not a signal.
_INFRASTRUCTURE_FAILURES = frozenset(
    {"llm_unavailable", "llm_refused", "budget_exhausted", "no_model"}
)


__all__ = ["POLL_BATCH", "QUEUE_TIMEOUT_SECONDS", "ParseWorker"]
