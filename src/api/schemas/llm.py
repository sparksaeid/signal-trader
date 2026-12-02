"""``/llm-providers`` -- the models that read the messages, and their order.

The same split the account endpoints use, for the same reason: ordinary settings
and credentials are separate schemas, so changing a label never runs the
credential path and setting a key never needs the rest of the row retyped.

**Nothing here ever carries an API key outward.** :class:`LlmProviderOut` has a
fingerprint and no ciphertext, matching the rule the exchange accounts follow --
no endpoint returns a stored secret, not even to the owner who set it.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field

from src.api.schemas.base import ApiRequest, ApiResponse, Timestamp

#: The client implementations that exist. A plain literal rather than a database
#: enum: adding a provider should be a release, not a migration.
ProviderCode = Literal["groq", "openrouter", "gemini", "openai_compat", "ollama"]


class LlmProviderOut(ApiResponse):
    """One model in the chain, as the settings screen reads it."""

    provider_id: int
    label: str
    provider: ProviderCode
    model: str
    base_url: str | None = None
    #: Lower is tried first. Sent so the client can render the order it will
    #: actually be tried in rather than assuming the array is sorted.
    priority: int
    is_enabled: bool
    #: Truncated hash of the key that is set, or ``None`` when none is. This is
    #: how the screen says "a key is configured" without the key existing
    #: anywhere outside the database.
    key_fingerprint: str | None = None
    #: What happened the last time this model was actually asked to answer.
    #: ``None`` is a third state and not a failure: never checked.
    last_check_ok: bool | None = None
    last_checked_at: Timestamp | None = None
    #: The provider's own sentence when it refused. Shown verbatim -- "model not
    #: found" and "invalid api key" send the owner to two different fields, and
    #: only the provider knows which it was.
    last_check_error: str | None = None
    created_at: Timestamp


class LlmProviderCreate(ApiRequest):
    """Add a model to the chain.

    ``api_key`` is write-only and goes straight into the same encrypted column
    an exchange secret uses. It is optional because a local Ollama does not have
    one, and because a row can be created and keyed in two steps.
    """

    label: Annotated[str, Field(min_length=1, max_length=120)]
    provider: ProviderCode
    model: Annotated[str, Field(min_length=1, max_length=128)]
    base_url: Annotated[str, Field(max_length=256)] | None = None
    api_key: Annotated[str, Field(min_length=8)] | None = None


class LlmProviderUpdate(ApiRequest):
    """Everything except the key, which has its own endpoint."""

    label: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    model: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    base_url: Annotated[str, Field(max_length=256)] | None = None
    is_enabled: bool | None = None


class LlmKeyUpdate(ApiRequest):
    """Replace the API key on one provider.

    Its own endpoint for the reason ``scripts/account_settings.py`` gives about
    exchange keys: mixing credentials into the settings patch means either
    typing a secret to rename a row, or a credential path that runs when no
    credential was sent.
    """

    api_key: Annotated[str, Field(min_length=8)]


class LlmCheckResult(ApiResponse):
    """What one real call to a model reported back.

    Carries the whole row as well, because a check writes to it -- the enabled
    flag, in particular, is turned off by a failure at add time -- and a client
    that had to refetch to see that would show a stale toggle in between.
    """

    ok: bool
    #: The provider's own words when it refused, or a short note when it worked.
    detail: str
    #: ``True`` when waiting is the right response: a timeout, a rate limit, or
    #: Groq's edge refusing this address, which clears by itself. ``False`` for
    #: a key or a model id that will be just as wrong tomorrow.
    retryable: bool
    provider: LlmProviderOut


class LlmProviderOrder(ApiRequest):
    """The whole chain's order, as a list of ids, first tried first.

    A complete list rather than one move at a time: reordering is a drag, and a
    per-row endpoint would need the client to compute and send a sequence of
    swaps that can half-fail and leave an order nobody chose.
    """

    provider_ids: Annotated[list[int], Field(min_length=1)]


__all__ = [
    "LlmCheckResult",
    "LlmKeyUpdate",
    "LlmProviderCreate",
    "LlmProviderOrder",
    "LlmProviderOut",
    "LlmProviderUpdate",
    "ProviderCode",
]
