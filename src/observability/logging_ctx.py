"""Correlation-id plumbing.

A single id is minted when a Telegram message is ingested and follows it through
parse -> gate -> trade -> order -> notification, so one grep reconstructs the
entire life of a signal.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, MutableMapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

correlation_id: ContextVar[str | None] = ContextVar("correlation_id", default=None)
_extra: ContextVar[dict[str, Any] | None] = ContextVar("log_extra", default=None)


def new_correlation_id() -> str:
    return uuid.uuid4().hex


@contextmanager
def log_context(**fields: Any) -> Iterator[str]:
    """Bind fields (and a correlation id) for the duration of the block."""
    cid = fields.pop("correlation_id", None) or correlation_id.get() or new_correlation_id()
    cid_token = correlation_id.set(cid)
    extra_token = _extra.set({**(_extra.get() or {}), **fields})
    try:
        yield cid
    finally:
        _extra.reset(extra_token)
        correlation_id.reset(cid_token)


def merge_context(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor: inject the ambient correlation id and bound fields."""
    cid = correlation_id.get()
    if cid:
        event_dict.setdefault("correlation_id", cid)
    for key, value in (_extra.get() or {}).items():
        event_dict.setdefault(key, value)
    return event_dict
