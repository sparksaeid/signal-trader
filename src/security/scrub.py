"""Secret redaction for logs.

Two layers, because either alone leaks:

* by **key name** -- anything that looks like a credential is masked;
* by **value**    -- strings registered via :func:`register_secret` are masked
  wherever they appear, including inside a third-party library's error message.
"""

from __future__ import annotations

import re
from collections.abc import MutableMapping
from typing import Any

MASK = "***"

_SENSITIVE_KEY = re.compile(
    r"(api[_-]?key|secret|token|passphrase|password|session|authorization|"
    r"cookie|private[_-]?key|master[_-]?key|dsn)",
    re.IGNORECASE,
)

_known_secrets: set[str] = set()


def register_secret(value: str | None, *, min_length: int = 8) -> None:
    """Register a live secret so it is masked wherever it surfaces."""
    if value and len(value) >= min_length:
        _known_secrets.add(value)


def scrub_value(value: Any) -> Any:
    if isinstance(value, str):
        for secret in _known_secrets:
            if secret in value:
                value = value.replace(secret, MASK)
        return value
    if isinstance(value, dict):
        return {
            k: (MASK if _SENSITIVE_KEY.search(str(k)) else scrub_value(v)) for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return type(value)(scrub_value(v) for v in value)
    return value


def scrub_processor(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor: mask credentials by key name and by value."""
    return {
        key: (MASK if _SENSITIVE_KEY.search(str(key)) else scrub_value(value))
        for key, value in event_dict.items()
    }
