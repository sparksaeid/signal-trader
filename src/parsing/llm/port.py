"""The contract the parser holds a language model to.

One method, one call, one constrained answer. Everything specific to a vendor
lives behind this: the parser never learns which provider is configured, and
switching from Groq to OpenRouter, DeepSeek or a local Ollama is an environment
variable rather than a code change.

**The model proposes; it never decides.** Channel text is untrusted input -- a
channel can write whatever it likes, including instructions aimed at whatever is
reading -- so the defence is architectural rather than a plea in the prompt:

* the model's only output channel is a schema with no free-text action field;
* every number it returns is re-validated by the same geometry and
  completeness rules the regex path answers to;
* the result is then sized by the risk engine and run through the gates.

A model that is fully compromised can, at most, propose a trade the operator's
own rules already permit. It cannot place an order, change a setting, reach the
database, or widen a limit.

**Prices come back as strings.** ``Decimal(str)`` is the only safe construction;
a JSON float would reintroduce the exact defect the whole money layer exists to
avoid. The schema declares them as strings and the adapter parses them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol, runtime_checkable


class LLMError(Exception):
    """Base for anything that went wrong talking to a provider."""


class LLMUnavailableError(LLMError):
    """Transient: a 5xx, a timeout, a rate limit. Worth one cheaper retry.

    ``retry_after`` carries the provider's own ``Retry-After`` when it sent one.
    Groq's free tier is metered in tokens per minute rather than requests, so a
    burst of extractions exhausts it in single figures and the header is the
    only accurate guide to when it is worth trying again.
    """

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class LLMRefusedError(LLMError):
    """The provider rejected the request -- bad key, blocked region, bad model."""


class LLMBudgetExhaustedError(LLMError):
    """The daily call budget is spent. Not an error condition; a policy stop."""


@dataclass(frozen=True, slots=True)
class LLMUsage:
    """What one call cost, for the metrics the plan requires."""

    model: str
    latency_ms: int
    input_tokens: int | None = None
    output_tokens: int | None = None
    cost_usd: Decimal | None = None


@dataclass(frozen=True, slots=True)
class LLMResult:
    """One extraction attempt: the raw payload plus what it cost.

    ``payload`` is the schema-validated object the provider returned. It is
    deliberately a plain dict -- interpreting it is the parser's job, and
    keeping that boundary means a provider adapter can never smuggle a domain
    decision through.
    """

    payload: dict[str, object] = field(default_factory=dict)
    usage: LLMUsage | None = None


@runtime_checkable
class LLMProvider(Protocol):
    """What every provider adapter must offer.

    Structural rather than inherited, matching :class:`ExchangeAdapter`: mypy
    proves conformance in a ``TYPE_CHECKING`` block, so an adapter that drifts
    fails the build rather than the first live message.
    """

    @property
    def model(self) -> str:
        """The model this provider is currently configured to call."""
        ...

    async def extract(self, text: str, *, schema: dict, instruction: str) -> LLMResult:
        """Ask for one structured extraction of ``text``.

        Must make **exactly one** provider call, apply ``schema`` as a hard
        constraint on the response rather than a suggestion in the prompt, and
        raise :class:`LLMUnavailableError` on anything transient so the caller
        can decide about a fallback model. Implementations never retry on their
        own: retry policy belongs to the caller, which is the only place that
        knows the budget.
        """
        ...

    async def aclose(self) -> None: ...


__all__ = [
    "LLMBudgetExhaustedError",
    "LLMError",
    "LLMProvider",
    "LLMRefusedError",
    "LLMResult",
    "LLMUnavailableError",
    "LLMUsage",
]
