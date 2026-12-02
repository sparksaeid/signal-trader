"""Crash reporting, with the secrets taken out first.

Sentry is the one component in this process that deliberately sends what it
knows to somebody else, which makes it the one place a leak is a *transmission*
rather than a line in a file somebody owns. This system holds exchange API keys,
a Telethon session string that is equivalent to the account itself, and a master
key that decrypts the rest. None of that may leave the box.

**Three layers, because the default configuration leaks all three ways.**

*PII off.* ``send_default_pii`` defaults to false in the SDK and is stated here
anyway, because it is the difference between a report and a copy of every
request header the Mini App sent.

*Every event through the log scrubber.* The same
:func:`~src.security.scrub.scrub_value` the logs use, run over the whole event
before it is handed to the transport. It works two ways at once -- by key name,
so anything called ``api_key`` or ``authorization`` is masked wherever it is
nested, and by value, so the specific strings registered at startup are replaced
even when they turn up inside a third-party exception message. That second half
is what catches ``ccxt`` printing the request it just signed.

*Local variables off.* A stack frame from inside the executor has the decrypted
credential sitting in a local, and ``include_local_variables`` would ship it.

**Errors become events; info becomes breadcrumbs.** structlog routes through
standard logging, so without saying otherwise every ``log.error`` in the
codebase would be an event and the quota would be gone by lunchtime on a day the
venue is flaky. Breadcrumbs from INFO give the same context attached to the
error that actually matters.

With no DSN configured this is a no-op that logs one line, which is the normal
state in development.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from src.config.logging import get_logger
from src.config.settings import Settings
from src.security.scrub import scrub_value

if TYPE_CHECKING:
    # Only for the signature. Importing the SDK at module scope would make a
    # checkout that never sets a DSN pay for it anyway.
    from sentry_sdk.types import Event
else:
    Event = dict

log = get_logger(__name__)

#: Transactions worth nothing and repeated forever. The container health check
#: runs every thirty seconds and is the same span every time.
_BORING = frozenset({"/health", "/health/ready", "/api/v1/health", "/api/v1/health/ready"})


def _before_send(event: Event, _hint: dict[str, Any]) -> Event | None:
    """Scrub every event on its way out.

    Returns the event rather than dropping it: the report is wanted, the
    credential inside it is not.
    """
    scrubbed = scrub_value(event)
    # ``Event`` is a TypedDict; the scrubber rebuilds a plain dict with the same
    # keys, which is the same object shape and not something mypy can see.
    return cast("Event", scrubbed) if isinstance(scrubbed, dict) else event


def _before_send_transaction(event: Event, hint: dict[str, Any]) -> Event | None:
    """Drop the health checks, scrub the rest."""
    name = event.get("transaction")
    if isinstance(name, str) and name in _BORING:
        return None
    return _before_send(event, hint)


def install(settings: Settings, *, version: str) -> bool:
    """Initialise Sentry if a DSN is configured. Returns whether it is on.

    Import is local rather than at module scope so that a checkout without the
    package -- or one that never sets a DSN -- pays nothing for it.
    """
    dsn = settings.sentry_dsn
    if not dsn:
        log.info("sentry.disabled", reason="SENTRY_DSN is not set")
        return False

    try:
        import sentry_sdk
        from sentry_sdk.integrations.logging import LoggingIntegration
    except ImportError:  # pragma: no cover - the dependency is declared
        log.warning("sentry.unavailable", detail="sentry-sdk is not installed")
        return False

    sentry_sdk.init(
        dsn=dsn,
        environment=settings.app_env,
        release=f"sst@{version}",
        # Off by default. Tracing a trading loop costs money and answers a
        # question nobody has asked yet; turn it up when there is one.
        traces_sample_rate=settings.sentry_traces_sample_rate,
        send_default_pii=False,
        # A frame from the executor holds a decrypted API key in a local.
        include_local_variables=False,
        max_breadcrumbs=50,
        before_send=_before_send,
        before_send_transaction=_before_send_transaction,
        integrations=[
            LoggingIntegration(level=logging.INFO, event_level=logging.ERROR),
        ],
    )
    log.info("sentry.enabled", environment=settings.app_env, release=version)
    return True


__all__ = ["install"]
