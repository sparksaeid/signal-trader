"""The owner's list of models, tried in their order.

:mod:`src.parsing.llm.openai_compat` builds one provider from configuration.
This builds however many the owner has configured, from the database, and
presents them to the parser as a single :class:`~src.parsing.llm.port.LLMProvider`
that tries each in turn.

**Why a chain and not a pair.** The configured shape was one primary and one
fallback, chosen at startup. The reason that is not enough is in ``LLMSettings``'
own docstring: Groq refuses roughly one call in twelve from a sanctioned address
at the network edge, and Google geo-checks the API key rather than the
connection. Which provider answers changes with the weather, so the owner needs
to say "Gemini, then Groq, then OpenRouter" and change their mind without an
edit and a restart.

**Why it re-reads.** The list is settings, and settings change while the process
is running. Holding the chain fixed at boot would mean a key pasted into the
Mini App during an outage did nothing until somebody restarted the service --
which is the moment it is least welcome. The rows are re-read on a short TTL, so
a change takes effect within seconds and a burst of messages does not turn into
a query per message.

**The configured default is always the last link**, never a replacement. A fresh
install reads messages before anybody opens the settings screen, an owner who
deletes every row gets the behaviour they had before the table existed -- and,
the case that actually bit, an owner who adds one model with a key this address
cannot use does not thereby lose the model that was working. It was the empty
list alone that fell back at first, so a single bad row took the bot's own model
out of reach and deleting the row was the only way back.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy import select

from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.models.llm import LlmProvider as LlmProviderRow
from src.db.uow import UnitOfWorkFactory
from src.parsing.llm.openai_compat import OpenAICompatProvider, base_url_for
from src.parsing.llm.port import (
    LLMRefusedError,
    LLMResult,
    LLMUnavailableError,
)
from src.security.crypto import SecretBox, llm_provider_aad

log = get_logger(__name__)

#: How long a resolved chain is reused before the rows are read again.
#:
#: Short enough that a key pasted into the Mini App works almost immediately,
#: long enough that a channel posting a burst does not make one query per
#: message. The rows change by hand, a few times ever.
REFRESH_SECONDS = 15.0


@dataclass(frozen=True, slots=True)
class _Link:
    """One provider in the chain, with the label to blame in a log line."""

    label: str
    provider: OpenAICompatProvider


class ProviderChain:
    """Every model the owner has enabled, tried in their order.

    Satisfies :class:`~src.parsing.llm.port.LLMProvider`, so the parse worker
    takes it exactly where it took a single provider and knows nothing about
    there being several.
    """

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        settings: Settings,
        box: SecretBox,
        *,
        default: OpenAICompatProvider | None = None,
        refresh_seconds: float = REFRESH_SECONDS,
        clock: object | None = None,
        on_extra_attempt: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._uow = uow_factory
        self._settings = settings
        self._box = box
        #: What to use when the owner has configured nothing.
        self._default = default
        self._refresh = refresh_seconds
        self._clock = clock or time.monotonic
        self._links: list[_Link] = []
        self._read_at: float | None = None
        #: Told about every link this tries *after* the first.
        #:
        #: The daily ceiling is counted by `read_message`, one unit per message,
        #: which was exact while a provider meant one HTTP call. A chain of four
        #: can make four, so a limit of "a thousand a day" was a thousand
        #: messages and up to four thousand calls -- and the multiplier applies
        #: precisely on the bad day the ceiling exists for. The first attempt is
        #: already counted by the caller; this reports the rest.
        self._on_extra_attempt = on_extra_attempt

    @property
    def model(self) -> str:
        """The model that would be tried first, for the log line on a parse.

        Best effort and deliberately not a database read: this is called to
        *describe* a parse, and a property that opens a transaction is a
        property that gets called in a loop by accident.
        """
        if self._links:
            return self._links[0].provider.model
        return self._default.model if self._default else ""

    async def extract(self, text: str, *, schema: dict, instruction: str) -> LLMResult:
        """Try each enabled provider in order, and raise only if all of them fail.

        **A refusal moves to the next link too, and that is a change.** It used
        to stop the chain, on the reasoning that a refusal is an answer and the
        next model would give the same one. That reasoning was written when
        "fallback" meant a cheaper model at the same vendor, and it does not
        survive the chain: :class:`LLMRefusedError` is a 401 or a 403, which is a
        statement about *one vendor's key from this address* and says nothing
        whatever about the next vendor's. This is the exact case the owner
        configures a chain for -- Google geo-checks the key, Groq refuses from a
        sanctioned address -- so one dead key at position one silently disabled
        every model behind it.

        A budget exhaustion still stops everything, because the ceiling is the
        owner's daily total rather than any one provider's, and spending the
        rest of it proving that is what the limit exists to prevent.

        What comes out when nothing answers is the *last* failure, and its type
        carries the operator's next move: unavailable means wait, refused means
        go and look at the keys. A chain that mixed both raises unavailable,
        because something in it might still come back on its own.
        """
        links = await self._resolve()
        # **The bot's own model is the last link, always.** It used to be the
        # chain only when the owner's list was empty -- so the moment they added
        # one model with a bad key, the working default they had before stopped
        # being reachable at all. That is what happened on the client's box: one
        # added model, every signal refused, and deleting the model was the only
        # way back. A list the owner wrote is a preference, not a replacement
        # for the thing that shipped working.
        if self._default is not None and not any(link.provider is self._default for link in links):
            links = [*links, _Link(label="configured", provider=self._default)]
        if not links:
            raise LLMUnavailableError("no model provider is configured")

        last: LLMUnavailableError | LLMRefusedError | None = None
        retryable = False
        for index, link in enumerate(links):
            if index and self._on_extra_attempt is not None:
                await self._on_extra_attempt()
            try:
                return await link.provider.extract(text, schema=schema, instruction=instruction)
            except (LLMUnavailableError, LLMRefusedError) as exc:
                last = exc
                retryable = retryable or isinstance(exc, LLMUnavailableError)
                log.warning(
                    "llm.link_failed",
                    label=link.label,
                    model=link.provider.model,
                    position=index + 1,
                    of=len(links),
                    kind=type(exc).__name__,
                    error=str(exc),
                )
        if last is None:  # pragma: no cover - unreachable with a non-empty chain
            raise LLMUnavailableError("every configured model provider was unreachable")
        if retryable and isinstance(last, LLMRefusedError):
            raise LLMUnavailableError(f"every model failed; the last refused: {last}") from last
        raise last

    async def aclose(self) -> None:
        for link in self._links:
            await link.provider.aclose()
        self._links = []
        if self._default is not None:
            await self._default.aclose()

    # ------------------------------------------------------------- internals

    async def _resolve(self) -> list[_Link]:
        """The current chain, re-reading the rows when the cache has aged out."""
        now = float(self._clock())  # type: ignore[operator]
        if self._read_at is not None and now - self._read_at < self._refresh:
            return self._links or self._fallback_links()

        try:
            rows = await self._rows()
        except Exception as exc:
            # A failed read is not an empty list, and the difference matters:
            # empty means "the owner has configured nothing, use the default",
            # while this means "we do not know what they configured".
            #
            # It must not escape either. `read_message` catches the three LLM
            # errors and nothing else, so a database error raised from inside
            # `extract` propagates all the way to `ParseWorker._safely`, which
            # marks the message FAILED -- no signal row, no reason, nothing on
            # the screen. The message that came out of this on a deployment
            # whose migrations had not been run was silence.
            #
            # So: keep serving whatever chain was last resolved, fall back to
            # the configured provider if there has never been one, and do not
            # move `_read_at` -- the next parse tries the query again rather
            # than waiting out the TTL.
            log.error("llm.chain_read_failed", error=str(exc), links=len(self._links))
            return self._links or self._fallback_links()

        self._read_at = now

        built: list[_Link] = []
        for row in rows:
            try:
                built.append(_Link(label=row.label, provider=self._build(row)))
            except Exception as exc:  # pragma: no cover - a bad row must not stop the rest
                log.warning("llm.link_unusable", label=row.label, error=str(exc))
        # Replaced wholesale rather than mutated, so a row the owner deleted
        # stops being called on the very next parse.
        self._links = built
        return built or self._fallback_links()

    def _fallback_links(self) -> list[_Link]:
        if self._default is None:
            return []
        return [_Link(label="configured", provider=self._default)]

    async def _rows(self) -> list[LlmProviderRow]:
        async with self._uow.read_only() as uow:
            # Owner-scoped, like every other read in this system. One owner
            # today, so this changes nothing now -- and that is exactly the
            # shape of the reference project's six unfiltered P&L queries,
            # which changed nothing until the day there were two users.
            stmt = (
                select(LlmProviderRow)
                .where(
                    LlmProviderRow.owner_id == uow.owner_id,
                    LlmProviderRow.is_enabled.is_(True),
                )
                .order_by(LlmProviderRow.priority, LlmProviderRow.id)
            )
            found = (await uow.session.execute(stmt)).scalars().all()
            # Everything needed to build a client is copied out here: the rows
            # do not outlive the transaction, and a detached row that lazy-loads
            # later is the bug this codebase copies values to avoid.
            return [
                LlmProviderRow(
                    id=row.id,
                    owner_id=row.owner_id,
                    label=row.label,
                    provider=row.provider,
                    model=row.model,
                    base_url=row.base_url,
                    api_key_ct=row.api_key_ct,
                    key_version=row.key_version,
                    priority=row.priority,
                    is_enabled=row.is_enabled,
                )
                for row in found
            ]

    def _build(self, row: LlmProviderRow) -> OpenAICompatProvider:
        key = "not-needed"
        if row.api_key_ct is not None:
            key = self._box.decrypt(
                row.api_key_ct, aad=llm_provider_aad(int(row.id), int(row.key_version))
            )
        return OpenAICompatProvider(
            self._settings,
            model=row.model,
            base_url=row.base_url or base_url_for(self._settings, row.provider),
            api_key=key,
            timeout_seconds=self._settings.llm.timeout_seconds,
        )


__all__ = ["REFRESH_SECONDS", "ProviderChain"]
