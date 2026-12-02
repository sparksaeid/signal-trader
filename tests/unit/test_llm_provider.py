"""The provider adapter: which failures are retryable, and where a retry goes.

The distinctions here were all learned from running against the real Groq
endpoint over a censored network, not reasoned out in advance.
"""

from __future__ import annotations

import httpx
import pytest

from src.config.settings import Settings
from src.parsing.llm.openai_compat import (
    _TRANSIENT,
    BASE_URLS,
    DEFAULT_MODELS,
    OpenAICompatProvider,
    api_key_for,
    base_url_for,
    build_fallback,
    build_provider,
)
from src.parsing.llm.port import LLMRefusedError, LLMUnavailableError


def settings(**kwargs: object) -> Settings:
    base: dict[str, object] = {
        "groq_api_key": "gk-test",
        "openrouter_api_key": "or-test",
        "proxy": {"enabled": False},
    }
    base.update(kwargs)
    return Settings(**base)  # type: ignore[arg-type]


class TestStatusClassification:
    def test_403_is_transient(self) -> None:
        """Measured, not assumed.

        Groq answers 403 with "Access denied. Please check your network
        settings." when it refuses the proxy's exit address -- roughly one call
        in twelve from here. The same message returned 200 nine seconds later.
        Filing it as permanent, which an earlier version did because 403 means
        Forbidden, silently discards one signal in twelve.
        """
        assert 403 in _TRANSIENT

    def test_401_is_not_transient(self) -> None:
        """A rejected key is rejected on the next call too."""
        assert 401 not in _TRANSIENT

    def test_400_is_not_transient(self) -> None:
        assert 400 not in _TRANSIENT

    @pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
    def test_the_usual_transients(self, status: int) -> None:
        assert status in _TRANSIENT


#: Built once, at import time, on purpose.
#:
#: ``Settings()`` reads ``.env`` from disk, and constructing it inside an async
#: test is a blocking filesystem call on the event loop -- which ``blockbuster``
#: fails the suite for, correctly. The same rule the production code follows:
#: settings are loaded once at startup and passed down, never re-read on a hot
#: path.
_SETTINGS = settings()


def provider_returning(handler) -> OpenAICompatProvider:
    """A provider wired to a mock transport instead of the network."""
    built = build_provider(_SETTINGS)
    built._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return built


class TestProviderErrors:
    async def test_403_raises_unavailable_not_refused(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"error": {"message": "Access denied."}})

        provider = provider_returning(handler)
        with pytest.raises(LLMUnavailableError):
            await provider.extract("x", schema={}, instruction="y")
        await provider.aclose()

    async def test_401_raises_refused(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"error": {"message": "bad key"}})

        provider = provider_returning(handler)
        with pytest.raises(LLMRefusedError):
            await provider.extract("x", schema={}, instruction="y")
        await provider.aclose()

    async def test_retry_after_is_carried(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, headers={"retry-after": "4"}, json={})

        provider = provider_returning(handler)
        with pytest.raises(LLMUnavailableError) as caught:
            await provider.extract("x", schema={}, instruction="y")
        assert caught.value.retry_after == 4.0
        await provider.aclose()

    async def test_a_timeout_is_transient(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectTimeout("slow")

        provider = provider_returning(handler)
        with pytest.raises(LLMUnavailableError):
            await provider.extract("x", schema={}, instruction="y")
        await provider.aclose()

    async def test_prose_instead_of_json_is_transient_not_a_parse_failure(self) -> None:
        """With strict schema mode this should be impossible.

        If it happens the provider is broken, not the message -- so it must not
        be blamed on the channel as an unreadable signal.
        """

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json={"choices": [{"message": {"content": "Sure! Here you go:"}}]}
            )

        provider = provider_returning(handler)
        with pytest.raises(LLMUnavailableError):
            await provider.extract("x", schema={}, instruction="y")
        await provider.aclose()


class TestCrossProviderFallback:
    def test_the_fallback_is_a_different_vendor(self) -> None:
        """The point of it.

        A smaller model on the same provider is refused from this address for
        exactly the reason the larger one was: the block is on the address, not
        the model.
        """
        config = settings(llm={"provider": "groq", "fallback_provider": "openrouter"})
        primary = build_provider(config)
        fallback = build_fallback(config)
        assert fallback is not None
        assert base_url_for(config, "groq") != base_url_for(config, "openrouter")
        assert primary.model != fallback.model

    def test_disabled_by_none(self) -> None:
        config = settings(llm={"provider": "groq", "fallback_provider": "none"})
        assert build_fallback(config) is None

    def test_never_falls_back_to_itself(self) -> None:
        config = settings(llm={"provider": "groq", "fallback_provider": "groq"})
        assert build_fallback(config) is None

    def test_missing_key_degrades_rather_than_crashes(self) -> None:
        """A second provider nobody configured should not stop the system."""
        config = Settings(
            groq_api_key="gk-test",
            openrouter_api_key=None,
            proxy={"enabled": False},
            llm={"provider": "groq", "fallback_provider": "openrouter"},  # type: ignore[arg-type]
        )
        assert build_fallback(config) is None

    def test_the_fallback_model_defaults_per_provider(self) -> None:
        config = settings(llm={"provider": "groq", "fallback_provider": "openrouter"})
        fallback = build_fallback(config)
        assert fallback is not None
        assert fallback.model == DEFAULT_MODELS["openrouter"]


class TestWiring:
    def test_every_provider_the_api_accepts_has_a_base_url(self) -> None:
        """Derived from the accepted set, not typed out again.

        This listed ``("groq", "openrouter", "ollama")`` by hand and passed
        while ``gemini`` -- an accepted `ProviderCode`, and the *first* option
        the Mini App's add form offers -- had no entry at all. `base_url_for`
        raised for it, `ProviderChain._build` caught that as an unusable row and
        dropped the link silently, so a Gemini model could be added, listed,
        shown at position one in the chain, and never once called.

        A hand-written list of the things a hand-written list is supposed to
        cover is not a guard. This one fails the moment a provider becomes
        offerable without becoming reachable.
        """
        from typing import get_args

        from src.api.schemas.llm import ProviderCode

        accepted = set(get_args(ProviderCode))
        assert accepted, "the literal moved; this guard is checking nothing"
        missing = accepted - set(BASE_URLS) - {"openai_compat"}
        assert not missing, f"offerable but unreachable: {sorted(missing)}"

    def test_the_one_provider_with_no_default_url_says_why(self) -> None:
        """`openai_compat` is the exception by definition -- it *is* the
        "somewhere else" option -- and it refuses with the variable to set."""
        with pytest.raises(LLMRefusedError, match="OPENAI_COMPAT_BASE_URL"):
            base_url_for(settings(), "openai_compat")

    def test_ollama_needs_no_key(self) -> None:
        """The one provider that works with no network at all.

        Worth keeping for exactly the reason the fallback exists: if the network
        is the thing being censored, the provider that needs none wins.
        """
        assert api_key_for(settings(), "ollama")

    def test_an_unknown_provider_is_refused_loudly(self) -> None:
        with pytest.raises(LLMRefusedError):
            base_url_for(settings(), "not-a-provider")
