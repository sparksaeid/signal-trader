from __future__ import annotations

import pytest

from src.security import scrub
from src.security.scrub import MASK, register_secret, scrub_processor

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _clean_registry():
    original = set(scrub._known_secrets)
    yield
    scrub._known_secrets.clear()
    scrub._known_secrets.update(original)


def test_sensitive_keys_are_masked() -> None:
    out = scrub_processor(None, "info", {"api_key": "abc", "event": "hi"})
    assert out["api_key"] == MASK
    assert out["event"] == "hi"


def test_registered_secret_is_masked_wherever_it_appears() -> None:
    register_secret("super-secret-token-value")
    out = scrub_processor(
        None, "info", {"event": "failed with super-secret-token-value in the body"}
    )
    assert "super-secret-token-value" not in out["event"]
    assert MASK in out["event"]


def test_secrets_are_masked_inside_nested_structures() -> None:
    register_secret("nested-secret-value")
    out = scrub_processor(None, "info", {"payload": {"detail": ["nested-secret-value"]}})
    assert out["payload"]["detail"] == [MASK]


def test_short_values_are_not_registered() -> None:
    """Registering 'a' would mask every 'a' in every log line."""
    register_secret("ab")
    out = scrub_processor(None, "info", {"event": "a fabulous day"})
    assert out["event"] == "a fabulous day"
