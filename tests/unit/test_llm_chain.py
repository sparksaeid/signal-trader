"""The owner's ordered list of models.

What this replaces was one primary and one fallback, fixed at startup from
environment variables. The reason that was not enough is in ``LLMSettings``' own
docstring: Groq refuses roughly one call in twelve from a sanctioned address at
the network edge, and Google geo-checks the API key rather than the connection.
Which provider answers changes with the weather, and answering it used to mean
an edit and a restart.

The behaviour worth pinning is therefore about *order*, *recovery* and *not
asking twice* -- not about HTTP, which the provider adapter owns.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from src.parsing.llm.port import (
    LLMBudgetExhaustedError,
    LLMRefusedError,
    LLMResult,
    LLMUnavailableError,
)

pytestmark = pytest.mark.unit


@dataclass
class FakeLink:
    """One provider, which answers, is unreachable, or refuses."""

    name: str
    fails_with: type[Exception] | None = None
    calls: list[str] = field(default_factory=list)

    @property
    def model(self) -> str:
        return self.name

    async def extract(self, text: str, *, schema: dict, instruction: str) -> LLMResult:
        self.calls.append(text)
        if self.fails_with is not None:
            raise self.fails_with(f"{self.name} said no")
        return LLMResult(payload={"answered_by": self.name})

    async def aclose(self) -> None:
        return None


class Chain:
    """`ProviderChain` with the database taken out.

    The class under test resolves rows into links and then walks them; the walk
    is the part with the decisions in it, so the resolution is stubbed and the
    walk is exercised directly.
    """

    def __init__(self, links: list[FakeLink]) -> None:
        from src.parsing.llm.chain import ProviderChain, _Link

        self.chain = ProviderChain.__new__(ProviderChain)
        self.chain._links = [_Link(label=link.name, provider=link) for link in links]  # type: ignore[misc,arg-type]
        self.chain._read_at = 0.0
        self.chain._refresh = 1e9  # never re-read during a test
        self.chain._clock = lambda: 0.0
        self.chain._default = None
        self.chain._on_extra_attempt = None

    async def extract(self) -> LLMResult:
        return await self.chain.extract("msg", schema={}, instruction="i")


async def test_the_first_provider_that_answers_wins() -> None:
    first = FakeLink("gemini")
    second = FakeLink("groq")

    result = await Chain([first, second]).extract()

    assert result.payload == {"answered_by": "gemini"}
    assert second.calls == [], "a provider after one that answered must not be called"


async def test_an_unreachable_provider_moves_to_the_next() -> None:
    """The case the chain exists for: the block is on the address, not the
    model, so the next link has to be somewhere else entirely."""
    blocked = FakeLink("groq", fails_with=LLMUnavailableError)
    spare = FakeLink("openrouter")

    result = await Chain([blocked, spare]).extract()

    assert result.payload == {"answered_by": "openrouter"}
    assert blocked.calls and spare.calls, "both were tried, in order"


async def test_every_provider_unreachable_raises_rather_than_inventing_an_answer() -> None:
    links = [FakeLink("a", fails_with=LLMUnavailableError), FakeLink("b", LLMUnavailableError)]
    with pytest.raises(LLMUnavailableError):
        await Chain(links).extract()


async def test_an_exhausted_budget_stops_the_chain() -> None:
    """The one failure that is genuinely about all of them.

    The ceiling is the owner's daily total, not any one provider's, so spending
    the rest of it asking three more models is what the limit exists to prevent.
    """
    spent = FakeLink("first", fails_with=LLMBudgetExhaustedError)
    next_up = FakeLink("second")

    with pytest.raises(LLMBudgetExhaustedError):
        await Chain([spent, next_up]).extract()

    assert next_up.calls == [], "the chain must not spend a second call on a settled answer"


async def test_a_refused_key_moves_to_the_next_vendor() -> None:
    """This used to stop the chain, and stopping was wrong.

    A refusal is a 401 or a 403: a statement about *one vendor's key from this
    address*. The reasoning for stopping -- "the next model would give the same
    answer" -- was written when the fallback was a cheaper model at the same
    vendor, and it does not survive a chain of different vendors with different
    keys. It is also the exact case the chain exists for: Google geo-checks the
    key and Groq refuses from a sanctioned address, so the owner's first link
    refusing is the normal Tuesday this feature was built for.

    While it stopped the chain, one dead key at position one silently disabled
    every model behind it.
    """
    dead_key = FakeLink("gemini", fails_with=LLMRefusedError)
    spare = FakeLink("groq")

    result = await Chain([dead_key, spare]).extract()

    assert result.payload == {"answered_by": "groq"}
    assert dead_key.calls and spare.calls, "both were tried, in order"


async def test_every_key_refused_raises_refused_rather_than_unavailable() -> None:
    """The two error types are two different instructions to the operator.

    Unavailable means wait; refused means go and look at the keys. An owner
    whose every key is dead must not be told to wait for a recovery that cannot
    happen.
    """
    links = [
        FakeLink("a", fails_with=LLMRefusedError),
        FakeLink("b", fails_with=LLMRefusedError),
    ]
    with pytest.raises(LLMRefusedError):
        await Chain(links).extract()


async def test_a_mix_of_refused_and_unreachable_raises_the_retryable_one() -> None:
    """Something in the chain might still come back on its own, and the parse
    worker's handling of the two differs -- so the recoverable reading wins."""
    links = [
        FakeLink("a", fails_with=LLMUnavailableError),
        FakeLink("b", fails_with=LLMRefusedError),
    ]
    with pytest.raises(LLMUnavailableError):
        await Chain(links).extract()


async def test_an_empty_chain_says_so_rather_than_returning_nothing() -> None:
    with pytest.raises(LLMUnavailableError, match="no model provider"):
        await Chain([]).extract()


async def test_the_model_property_names_the_one_tried_first() -> None:
    # It labels the parse in the log line, so it has to be the one that would
    # actually run -- and it must not open a transaction to answer.
    chain = Chain([FakeLink("gemini"), FakeLink("groq")]).chain
    assert chain.model == "gemini"


class TestTheRowsCannotBeRead:
    """A database that will not answer must not become a parser that crashes.

    `read_message` catches three LLM errors and nothing else, so anything raised
    from inside `extract` travels all the way up to `ParseWorker._safely`, which
    marks the message FAILED and writes no signal row at all. The owner sees
    nothing: no card, no reason, no reject code -- the message simply is not
    there. A deployment whose migrations had not been run would do exactly this
    on every message, and the only trace is one `parse.failed` in the log.
    """

    def _chain(self, *, default=None, rows=None):
        from src.parsing.llm.chain import ProviderChain

        chain = ProviderChain.__new__(ProviderChain)
        chain._links = []
        chain._read_at = None
        chain._refresh = 1e9
        chain._clock = lambda: 0.0
        chain._default = default
        chain._on_extra_attempt = None
        chain._rows = rows  # type: ignore[method-assign]
        return chain

    async def _boom(self):
        raise RuntimeError('relation "llm_provider" does not exist')

    async def test_a_failed_read_falls_back_to_the_configured_provider(self) -> None:
        default = FakeLink("configured")
        chain = self._chain(default=default, rows=self._boom)

        result = await chain.extract("msg", schema={}, instruction="i")

        assert result.payload == {"answered_by": "configured"}

    async def test_a_failed_read_keeps_the_chain_it_already_had(self) -> None:
        """Losing the connection for a moment must not empty a working chain."""
        from src.parsing.llm.chain import _Link

        chain = self._chain(rows=self._boom)
        already = FakeLink("groq")
        chain._links = [_Link(label="groq", provider=already)]  # type: ignore[arg-type]

        result = await chain.extract("msg", schema={}, instruction="i")

        assert result.payload == {"answered_by": "groq"}

    async def test_a_failed_read_is_retried_on_the_next_parse(self) -> None:
        """`_read_at` must not advance on a failure, or a blip would be cached
        for the whole TTL while the owner waits for a key they already pasted."""
        chain = self._chain(rows=self._boom)
        with pytest.raises(LLMUnavailableError):
            await chain.extract("msg", schema={}, instruction="i")
        assert chain._read_at is None


class TestTheConfiguredDefaultIsTheLastLink:
    """What the client hit, and the reason it could only be fixed by deleting.

    They added one model of their own. Its key was refused from that address, so
    every signal came back "the model refused the request" -- and the bot's own
    configured model, which had been reading messages perfectly well the day
    before, was never tried. `_fallback_links()` was consulted only when the
    resolved list was *empty*, so adding a single bad row replaced the working
    default rather than being preferred over it.

    A list the owner writes is a preference. It is not a promise that the thing
    which shipped working should stop being reachable.
    """

    def _chain(self, links, default):
        from src.parsing.llm.chain import ProviderChain, _Link

        chain = ProviderChain.__new__(ProviderChain)
        chain._links = [_Link(label=link.name, provider=link) for link in links]
        chain._read_at = 0.0
        chain._refresh = 1e9
        chain._clock = lambda: 0.0
        chain._default = default
        chain._on_extra_attempt = None
        return chain

    async def test_the_owners_only_model_refusing_falls_through_to_it(self) -> None:
        dead = FakeLink("mine", fails_with=LLMRefusedError)
        shipped = FakeLink("configured")

        result = await self._chain([dead], shipped).extract("m", schema={}, instruction="i")

        assert result.payload == {"answered_by": "configured"}
        assert dead.calls, "the owner's choice is still tried first"

    async def test_it_is_tried_last_rather_than_first(self) -> None:
        """The owner's order is the owner's. The default is a backstop, not a
        competitor for first place."""
        mine = FakeLink("mine")
        shipped = FakeLink("configured")

        result = await self._chain([mine], shipped).extract("m", schema={}, instruction="i")

        assert result.payload == {"answered_by": "mine"}
        assert shipped.calls == []

    async def test_everything_failing_still_raises(self) -> None:
        links = [FakeLink("mine", fails_with=LLMRefusedError)]
        shipped = FakeLink("configured", fails_with=LLMRefusedError)

        with pytest.raises(LLMRefusedError):
            await self._chain(links, shipped).extract("m", schema={}, instruction="i")

    async def test_a_default_already_in_the_chain_is_not_tried_twice(self) -> None:
        """An empty owner list resolves to the default already; appending it a
        second time would double every call on a fresh install."""
        shipped = FakeLink("configured")
        chain = self._chain([shipped], shipped)

        await chain.extract("m", schema={}, instruction="i")

        assert len(shipped.calls) == 1


async def test_every_link_after_the_first_is_counted_against_the_budget() -> None:
    """The daily ceiling counted one unit per *message*.

    That was exact while a provider meant one HTTP call. A chain of four can
    make four, so "a thousand a day" was a thousand messages and up to four
    thousand calls -- and the multiplier lands on the bad day the ceiling exists
    for, because the chain only tries the next link when one fails.
    """
    from src.parsing.llm.chain import ProviderChain, _Link

    spent: list[int] = []

    async def consume() -> None:
        spent.append(1)

    chain = ProviderChain.__new__(ProviderChain)
    chain._links = [
        _Link(label=link.name, provider=link)
        for link in (
            FakeLink("a", fails_with=LLMUnavailableError),
            FakeLink("b", fails_with=LLMUnavailableError),
            FakeLink("c"),
        )
    ]
    chain._read_at = 0.0
    chain._refresh = 1e9
    chain._clock = lambda: 0.0
    chain._default = None
    chain._on_extra_attempt = consume

    await chain.extract("msg", schema={}, instruction="i")

    # Three links tried, and the caller already counted the first.
    assert len(spent) == 2
