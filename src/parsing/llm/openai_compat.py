"""One adapter for every provider that speaks the OpenAI chat protocol.

Groq, OpenRouter, DeepSeek, Together, a local Ollama -- all the same wire
format, so all the same code. That is the whole reason the client's switch from
Gemini to Groq cost nothing: the portable thing is the protocol, not the vendor
SDK.

No vendor SDK is used, deliberately. ``google-genai`` would have brought a
client with nowhere to attach a proxy, which is precisely how the reference
project ended up with the single most censorship-sensitive dependency in the
system running unproxied. Everything here goes through :mod:`src.net.http`, and
a unit test walks the AST to make sure no module outside it builds an HTTP
client.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from src.config.logging import get_logger
from src.config.settings import Settings
from src.net.http import make_async_client
from src.parsing.llm.port import (
    LLMRefusedError,
    LLMResult,
    LLMUnavailableError,
    LLMUsage,
)

log = get_logger(__name__)

#: Base URLs for the providers named in ``LLM__PROVIDER``. ``openai_compat``
#: takes its own from ``OPENAI_COMPAT_BASE_URL``.
BASE_URLS: dict[str, str] = {
    "groq": "https://api.groq.com/openai/v1",
    "openrouter": "https://openrouter.ai/api/v1",
    # Google's OpenAI-compatible surface, not the native `generateContent` one.
    #
    # **This entry was missing, and `gemini` is the first provider the Mini
    # App's add form offers.** `base_url_for` raised "no base URL known for
    # provider 'gemini'", `ProviderChain._build` caught it as an unusable row
    # and dropped the link without a word, and an owner who added Gemini -- the
    # pre-selected choice -- got a model that was saved, listed, shown at
    # position one, and could not be called. The settings screen offered no URL
    # field for it either, because the form marks Gemini as needing none, which
    # was true and useless.
    #
    # Nothing else in this file changes: the endpoint speaks
    # `POST /chat/completions` with a bearer token and supports `json_schema`
    # response formats, which is the whole contract `OpenAICompatProvider` has.
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "ollama": "http://localhost:11434/v1",
}

#: Default model per provider, used when the fallback names no model of its own.
#:
#: Verified against the accounts rather than recalled -- the same check that
#: caught ``llama-3.3-70b-versatile`` not existing on this Groq account. Of the
#: 22 free OpenRouter models, six advertise structured output and four of those
#: returned the correct extraction for a real Persian signal. This one used the
#: fewest tokens of the four and is the largest.
DEFAULT_MODELS: dict[str, str] = {
    "groq": "openai/gpt-oss-120b",
    "openrouter": "nvidia/nemotron-3-super-120b-a12b:free",
    "gemini": "gemini-3.5-flash-lite",
    "ollama": "llama3.1",
}

#: Statuses worth retrying. Everything else is a real answer: a 400 means the
#: request was wrong and repeating it will not help.
#:
#: **403 is in here, and that is not a guess.** Measured over the corpus it
#: appears on roughly one call in twelve, and the body says so plainly::
#:
#:     {"error":{"message":"Access denied. Please check your network settings."}}
#:
#: It is Groq's edge refusing the proxy's exit address, not a credential
#: problem: the same message that got a 403 returned 200 nine seconds later,
#: and two others that 403'd during a batch returned 200 twice each on retry.
#: Treating it as a permanent refusal -- which an earlier version did, on the
#: reasonable-sounding grounds that 403 means Forbidden -- silently loses one
#: signal in twelve to a condition that clears by itself.
#:
#: 401 stays out: a rejected key is rejected on the next call too.
_TRANSIENT = frozenset({403, 408, 429, 500, 502, 503, 504})

#: The most an extraction may write, reasoning included. A reply is a few
#: hundred tokens; the cap matters because Groq reserves a request's *maximum*
#: against the per-minute budget before it runs, and with no cap that
#: reservation alone refused the second message of a minute.
MAX_COMPLETION_TOKENS = 1200


def _takes_reasoning_effort(base_url: str, model: str) -> bool:
    """Groq's gpt-oss models accept ``reasoning_effort``; others may reject it."""
    return "groq.com" in base_url and model.startswith("openai/gpt-oss")


class OpenAICompatProvider:
    """Chat-completions with a strict JSON schema, one call per extraction."""

    def __init__(
        self,
        settings: Settings,
        *,
        model: str,
        base_url: str,
        api_key: str,
        timeout_seconds: float,
    ) -> None:
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._client = make_async_client(settings, "llm", timeout=timeout_seconds)
        self._reasoning_effort = settings.llm.reasoning_effort

    @property
    def model(self) -> str:
        return self._model

    async def extract(self, text: str, *, schema: dict, instruction: str) -> LLMResult:
        """One call. No internal retry -- the caller owns that decision.

        The channel's text is sent as a ``user`` message and the rules as
        ``system``, which is the strongest separation the protocol offers. It is
        not a security boundary on its own, which is why the schema below is the
        thing actually relied on: there is no field in it through which the
        model could express an action.
        """
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": text},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "signal", "strict": True, "schema": schema},
            },
            # Deterministic: the same message must parse the same way twice, or
            # a replay proves nothing and a corpus test measures noise.
            "temperature": 0,
            "max_completion_tokens": MAX_COMPLETION_TOKENS,
        }
        if self._reasoning_effort and _takes_reasoning_effort(self._base_url, self._model):
            body["reasoning_effort"] = self._reasoning_effort

        started = time.monotonic()
        try:
            response = await self._client.post(
                f"{self._base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise LLMUnavailableError(f"{type(exc).__name__}: {exc}") from exc

        latency_ms = int((time.monotonic() - started) * 1000)

        if response.status_code in _TRANSIENT:
            raise LLMUnavailableError(
                f"HTTP {response.status_code} from {self._base_url}: {_provider_message(response)}",
                retry_after=_retry_after(response),
            )
        if response.status_code >= 400:
            # The body is deliberately not included here: a 401 body can echo
            # back the key that was rejected.
            raise LLMRefusedError(f"HTTP {response.status_code} from {self._base_url}")

        return self._read(response, latency_ms)

    def _read(self, response: httpx.Response, latency_ms: int) -> LLMResult:
        try:
            envelope = response.json()
            content = envelope["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError) as exc:
            raise LLMUnavailableError(f"malformed response envelope: {exc}") from exc

        try:
            payload = json.loads(content)
        except ValueError as exc:
            # With strict schema mode this should be impossible. If it happens,
            # the answer is a broken provider rather than a broken message --
            # so it is transient, not a parse failure to blame on the channel.
            raise LLMUnavailableError(f"content was not JSON: {exc}") from exc

        if not isinstance(payload, dict):
            raise LLMUnavailableError(f"expected a JSON object, got {type(payload).__name__}")

        usage = envelope.get("usage") or {}
        return LLMResult(
            payload=payload,
            usage=LLMUsage(
                model=self._model,
                latency_ms=latency_ms,
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
            ),
        )

    async def probe(self) -> str:
        """Prove this model actually answers, for the smallest call that can.

        Added because a key that does not work is indistinguishable, from the
        settings screen, from one that does -- and the difference only shows up
        as every signal being refused, hours later, in a sentence about the
        model. The client added a provider, watched every message come back
        "the model refused the request", and had to delete it to get the bot
        reading again.

        **A real completion, not a ``GET /models``.** Listing models proves the
        key is accepted and nothing else: not that this *model id* exists on
        this account, not that this base URL is the right one for this provider,
        and on OpenRouter not that the account has credit. The failure this is
        meant to catch is any of those. One token of output is a fraction of a
        thousandth of a cent, and it is paid once, when the owner presses save.

        **With ``response_format``, for the same reason.** The first draft left
        it out on the grounds that structured output was not what was being
        tested. That is wrong: ``extract`` sends a strict JSON schema on every
        real call, so a model that answers prose and cannot do schema-mode does
        not "mostly work" -- it fails every signal, which is precisely the state
        this check exists to catch before the owner walks away from the screen.
        A check that passes on a model that will refuse every message is worse
        than no check, because it is believed.

        Returns the model's reply, which is never read -- the value is that a
        reply exists. Raises the same two errors ``extract`` does, so a caller
        can tell "wrong key" from "try again later".
        """
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": 'Answer with {"ok": true} and nothing else.'},
                {"role": "user", "content": "ping"},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "probe",
                    "strict": True,
                    "schema": {
                        "type": "object",
                        "properties": {"ok": {"type": "boolean"}},
                        "required": ["ok"],
                        "additionalProperties": False,
                    },
                },
            },
            # Room for the answer *and* whatever the model thinks first.
            #
            # This was 32, on the reasoning that `{"ok":true}` is eleven
            # characters. Measured against the real Groq account it returned
            #
            #     HTTP 400  Failed to validate JSON. Please adjust your prompt.
            #
            # because `openai/gpt-oss-120b` is a reasoning model: it spends
            # tokens before it emits the structured answer, and a cap that low
            # truncates the JSON it was told to produce. A working model would
            # have been reported broken, which is worse than not checking --
            # the owner would have deleted a key that was fine.
            #
            # 512 is still a fraction of a cent, paid once, when they press save.
            "max_tokens": 512,
            "temperature": 0,
        }
        try:
            response = await self._client.post(
                f"{self._base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise LLMUnavailableError(f"{type(exc).__name__}: {exc}") from exc

        if response.status_code in _TRANSIENT:
            raise LLMUnavailableError(
                f"HTTP {response.status_code} from {self._base_url}: {_provider_message(response)}",
                retry_after=_retry_after(response),
            )
        if response.status_code >= 400:
            # The provider's own sentence, which for a probe is the whole point:
            # "model not found" and "invalid api key" send the owner to two
            # different fields. Safe here in a way it is not on `extract`,
            # because nothing in this request body is a credential and the
            # message is shown only to the owner who just typed it.
            raise LLMRefusedError(
                f"HTTP {response.status_code} from {self._base_url}: {_provider_message(response)}"
            )

        try:
            envelope = response.json()
            content = str(envelope["choices"][0]["message"].get("content") or "")
        except (ValueError, KeyError, IndexError) as exc:
            raise LLMUnavailableError(f"malformed response envelope: {exc}") from exc

        # The envelope came back; now hold it to the same bar `extract` does.
        # A provider that accepts `response_format` and then answers prose
        # anyway is one every signal will fail on, and it would otherwise pass
        # this check.
        try:
            json.loads(content)
        except ValueError as exc:
            raise LLMRefusedError(
                f"answered, but not in the JSON schema this parser requires: {exc}"
            ) from exc
        return content

    async def aclose(self) -> None:
        await self._client.aclose()


def _provider_message(response: httpx.Response) -> str:
    """The provider's own explanation, for the transient statuses only.

    Worth surfacing because the three transient cases need different operator
    responses and only the text distinguishes them: a token-per-minute limit, a
    blocked exit address, and a genuine outage all arrive as a status code with
    no other clue. Never called for 401, whose body can contain the key.
    """
    try:
        payload = response.json()
    except ValueError:
        return response.text[:120]
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return str(error["message"])[:200]
    return ""


def _retry_after(response: httpx.Response) -> float | None:
    """Seconds the provider asked us to wait, if it said."""
    raw = response.headers.get("retry-after")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def base_url_for(settings: Settings, provider: str | None = None) -> str:
    provider = provider or settings.llm.provider
    if provider == "openai_compat":
        if not settings.openai_compat_base_url:
            raise LLMRefusedError("LLM__PROVIDER=openai_compat needs OPENAI_COMPAT_BASE_URL")
        return settings.openai_compat_base_url
    if provider in BASE_URLS:
        return BASE_URLS[provider]
    raise LLMRefusedError(f"no base URL known for provider {provider!r}")


def api_key_for(settings: Settings, provider: str | None = None) -> str:
    """The key for a provider.

    Ollama is the exception: a local model needs no credential, which is the
    whole reason it is worth keeping as an option. If the network is the thing
    being censored, the provider that needs no network wins.
    """
    provider = provider or settings.llm.provider
    secret = {
        "groq": settings.groq_api_key,
        "openrouter": settings.openrouter_api_key,
        "gemini": settings.gemini_api_key,
        "openai_compat": settings.openai_compat_api_key,
    }.get(provider)
    if secret is not None:
        return secret.get_secret_value()
    if provider == "ollama":
        return "not-needed"
    raise LLMRefusedError(f"no API key configured for provider {provider!r}")


def build_provider(
    settings: Settings, *, model: str | None = None, provider: str | None = None
) -> OpenAICompatProvider:
    """Construct one provider. Defaults to the configured primary."""
    name = provider or settings.llm.provider
    return OpenAICompatProvider(
        settings,
        model=model or (settings.llm.model if provider is None else DEFAULT_MODELS.get(name, "")),
        base_url=base_url_for(settings, name),
        api_key=api_key_for(settings, name),
        timeout_seconds=settings.llm.timeout_seconds,
    )


def build_fallback(settings: Settings) -> OpenAICompatProvider | None:
    """The *other* provider to try when the primary cannot be reached.

    Deliberately a different vendor, not a smaller model on the same one. Groq
    refuses this region at the network edge -- roughly one call in twelve
    returns 403 "Access denied. Please check your network settings." -- and no
    choice of model changes the address the request comes from. A same-provider
    fallback would fail for exactly the reason the primary did.

    Returns ``None`` when disabled or unconfigured, which the caller treats as
    "no fallback" rather than an error: a missing second provider should degrade
    the system, not stop it.
    """
    name = settings.llm.fallback_provider
    if name == "none" or name == settings.llm.provider:
        return None
    try:
        return build_provider(settings, provider=name, model=settings.llm.fallback_provider_model)
    except LLMRefusedError:
        # No key configured for it. Not fatal, and not worth crashing a boot over.
        log.warning("llm.fallback_unconfigured", provider=name)
        return None


__all__ = [
    "BASE_URLS",
    "DEFAULT_MODELS",
    "OpenAICompatProvider",
    "api_key_for",
    "base_url_for",
    "build_fallback",
    "build_provider",
]
