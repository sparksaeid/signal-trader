"""What this process is doing, as numbers a machine can watch.

Logs answer "what happened"; these answer "is it still happening". The
difference matters most for the failures that are *silent*: a reconciler that
stopped looping writes no error line, and a position left unprotected looks
exactly like a position that is fine until somebody reads the row.

**Three rules shaped this file.**

*Bounded labels only.* Every label here has a small, fixed range -- an account
id, a venue, a deny code, a route template. Nothing is labelled by symbol, by
correlation id or by raw URL path: a label with an open range turns one metric
into a million and takes the scrape down with it.

*Recording is unconditional, serving is not.* ``METRICS_ENABLED=false`` stops the
endpoint, never the counters. An incremented integer costs nothing, and a switch
that also stopped recording would mean the numbers are missing exactly when
somebody turns them on to find out what went wrong.

*Serving happens off the event loop.* ``prometheus_client`` runs its exporter in
a plain thread, and that is the right shape rather than a concession: the metric
most worth having here is event-loop lag, and an endpoint served *by* the event
loop cannot report that the event loop is stuck. When the loop wedges, the
scrape still answers -- which is the only moment the answer is interesting.

Bound to loopback by default, and that is a security decision rather than a
default copied from a tutorial. The API origin is public: a Cloudflare tunnel in
development, a real domain later. Exposing ``/metrics`` there would publish
position counts, realized P&L, account labels and channel names to anyone who
learns the URL. These never leave the box unless somebody deliberately forwards
the port.
"""

from __future__ import annotations

import threading
from typing import Any

from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram, Info
from prometheus_client import start_http_server as _start_http_server

from src.config.logging import get_logger

log = get_logger(__name__)

#: Our own registry rather than the process-global default.
#:
#: The default one is shared with any library that decides to register
#: something, and it is also what makes a second import in a test suite raise
#: "Duplicated timeseries". Owning the registry means the scrape contains
#: exactly what this file declares, and a test can build a fresh one.
REGISTRY = CollectorRegistry(auto_describe=True)

_PREFIX = "sst"


# ---------------------------------------------------------------- build info
BUILD = Info(
    f"{_PREFIX}_build", "Version and environment of the running process", registry=REGISTRY
)


# --------------------------------------------------------------- event loop
#: Buckets chosen around what each range *means* here, not round numbers.
#: Under 50 ms is healthy. 50-250 ms is a slow query or a big render. Past a
#: second, something blocking is running on the loop and orders are queuing
#: behind it -- which is the case this whole codebase is written to avoid.
LOOP_LAG = Histogram(
    f"{_PREFIX}_event_loop_lag_seconds",
    "How late a sleep that asked for a fixed delay actually woke up",
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    registry=REGISTRY,
)
LOOP_LAG_PEAK = Gauge(
    f"{_PREFIX}_event_loop_lag_peak_seconds",
    "Worst loop lag seen since the process started",
    registry=REGISTRY,
)


# ------------------------------------------------------------------- tasks
TASK_RESTARTS = Counter(
    f"{_PREFIX}_task_restarts_total",
    "Times a supervised task crashed and was restarted",
    ["task", "critical"],
    registry=REGISTRY,
)
TASK_UP = Gauge(
    f"{_PREFIX}_task_up",
    "1 while a supervised task is inside its factory coroutine",
    ["task"],
    registry=REGISTRY,
)


# --------------------------------------------------------------------- api
HTTP_REQUESTS = Counter(
    f"{_PREFIX}_http_requests_total",
    "HTTP requests served, by route template",
    ["method", "route", "status"],
    registry=REGISTRY,
)
HTTP_LATENCY = Histogram(
    f"{_PREFIX}_http_request_seconds",
    "Time to serve an HTTP request",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
    registry=REGISTRY,
)


# ---------------------------------------------------------------- exchange
EXCHANGE_CALLS = Counter(
    f"{_PREFIX}_exchange_calls_total",
    "Calls made to a venue API",
    ["venue", "method", "outcome"],
    registry=REGISTRY,
)
EXCHANGE_LATENCY = Histogram(
    f"{_PREFIX}_exchange_call_seconds",
    "Round-trip time of a venue API call",
    ["venue", "method"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
    registry=REGISTRY,
)
BREAKER_OPEN = Gauge(
    f"{_PREFIX}_circuit_breaker_open",
    "1 while an account circuit breaker is open",
    ["account_id"],
    registry=REGISTRY,
)
ACCOUNT_HEALTHY = Gauge(
    f"{_PREFIX}_account_healthy",
    "1 when an exchange account last health check passed",
    ["account_id"],
    registry=REGISTRY,
)


# ----------------------------------------------------------------- trading
ORDERS_PLACED = Counter(
    f"{_PREFIX}_orders_placed_total",
    "Orders accepted by a venue",
    ["venue", "kind"],
    registry=REGISTRY,
)
ORDER_FAILURES = Counter(
    f"{_PREFIX}_order_failures_total",
    "Orders a venue refused or that raised on the way out",
    ["venue", "kind"],
    registry=REGISTRY,
)
SIGNALS_DENIED = Counter(
    f"{_PREFIX}_signals_denied_total",
    "Signals a pre-trade gate refused, by deny code",
    ["code"],
    registry=REGISTRY,
)
POSITIONS_OPEN = Gauge(
    f"{_PREFIX}_positions_open",
    "Open positions, as the database last agreed with the venue",
    registry=REGISTRY,
)
#: The single most important number in this file.
#:
#: An open position whose stop the venue does not hold is the one state this
#: system exists to prevent. It is also invisible in a log: nothing failed, no
#: line was written, and the row simply says ``protected = false``. Alert on
#: this above zero for more than a minute and nothing else here matters as much.
POSITIONS_UNPROTECTED = Gauge(
    f"{_PREFIX}_positions_unprotected",
    "Open positions with no acknowledged stop at the venue",
    registry=REGISTRY,
)
KILL_SWITCH = Gauge(
    f"{_PREFIX}_kill_switch_engaged",
    "1 while the kill switch is engaged",
    registry=REGISTRY,
)


# -------------------------------------------------------------- reconciler
RECONCILES = Counter(
    f"{_PREFIX}_reconciles_total",
    "Reconciliation sweeps, by outcome",
    ["outcome"],
    registry=REGISTRY,
)
RECONCILE_DRIFT = Counter(
    f"{_PREFIX}_reconcile_drift_total",
    "Disagreements the reconciler found and repaired",
    ["kind"],
    registry=REGISTRY,
)
#: Unix seconds of the last sweep that finished. A reconciler that quietly
#: stopped looping is the failure this metric exists for: it writes no error,
#: and everything downstream keeps sizing positions against counts nobody has
#: verified since. Alert on ``time() - this > 5 * interval``.
LAST_RECONCILE = Gauge(
    f"{_PREFIX}_last_reconcile_timestamp_seconds",
    "When the last reconciliation sweep finished",
    registry=REGISTRY,
)


# ------------------------------------------------------------ parsing / llm
MESSAGES_INGESTED = Counter(
    f"{_PREFIX}_messages_ingested_total",
    "Telegram messages recorded from a watched channel",
    registry=REGISTRY,
)
PARSE_RESULTS = Counter(
    f"{_PREFIX}_parse_results_total",
    "Parse attempts, by what came out",
    ["result"],
    registry=REGISTRY,
)
LLM_CALLS = Counter(
    f"{_PREFIX}_llm_calls_total",
    "Model calls, by provider and outcome",
    ["provider", "outcome"],
    registry=REGISTRY,
)
LLM_BUDGET_SPENT = Gauge(
    f"{_PREFIX}_llm_budget_spent_today",
    "Model calls charged against today ceiling",
    registry=REGISTRY,
)
LLM_BUDGET_LIMIT = Gauge(
    f"{_PREFIX}_llm_budget_limit",
    "The configured daily ceiling on model calls",
    registry=REGISTRY,
)


# ---------------------------------------------------------------- outbox
NOTIFICATIONS = Counter(
    f"{_PREFIX}_notifications_total",
    "Outbox rows resolved, by kind and outcome",
    ["kind", "outcome"],
    registry=REGISTRY,
)
OUTBOX_PENDING = Gauge(
    f"{_PREFIX}_outbox_pending",
    "Notifications waiting to be delivered",
    registry=REGISTRY,
)
#: Rows that exhausted their retries. Never retried automatically -- so a
#: number above zero here is a message the owner was supposed to get and did
#: not, sitting still until a person runs the retry script.
OUTBOX_DEAD = Gauge(
    f"{_PREFIX}_outbox_dead",
    "Notifications that gave up and need a person",
    registry=REGISTRY,
)


# ------------------------------------------------------------------ server
_server_lock = threading.Lock()
_server: Any = None


def describe_build(*, version: str, environment: str) -> None:
    """Stamp the scrape with what is actually running.

    Cheap, and the first question of every incident: is the box running the
    build you think it is.
    """
    BUILD.info({"version": version, "environment": environment})


def start_metrics_server(*, host: str, port: int) -> bool:
    """Serve the registry over HTTP, in a thread. Idempotent.

    Returns whether a server is now listening. A failure to bind is logged and
    swallowed on purpose: metrics are how you watch a trading process, never a
    reason to refuse to start one. A port already taken usually means a previous
    process has not finished dying, and that is worth a line rather than a crash.
    """
    global _server
    with _server_lock:
        if _server is not None:
            return True
        try:
            _server, _thread = _start_http_server(port=port, addr=host, registry=REGISTRY)
        except OSError as exc:
            log.error("metrics.bind_failed", host=host, port=port, error=str(exc))
            return False
        log.info("metrics.listening", host=host, port=port)
        return True


def stop_metrics_server() -> None:
    """Shut the exporter down, so a test or a restart does not leak the port."""
    global _server
    with _server_lock:
        if _server is None:
            return
        try:
            _server.shutdown()
        except Exception:  # pragma: no cover - shutdown must not raise
            log.warning("metrics.shutdown_failed", exc_info=True)
        _server = None


def value_of(name: str, **labels: str) -> float | None:
    """Read one sample back. For tests and for ``scripts/``.

    ``prometheus_client`` has no public getter on a labelled child, and reaching
    into ``_value`` in a test is how a test starts depending on the internals of
    a library.
    """
    return REGISTRY.get_sample_value(name, labels or None)


__all__ = [
    "ACCOUNT_HEALTHY",
    "BREAKER_OPEN",
    "BUILD",
    "EXCHANGE_CALLS",
    "EXCHANGE_LATENCY",
    "HTTP_LATENCY",
    "HTTP_REQUESTS",
    "KILL_SWITCH",
    "LAST_RECONCILE",
    "LLM_BUDGET_LIMIT",
    "LLM_BUDGET_SPENT",
    "LLM_CALLS",
    "LOOP_LAG",
    "LOOP_LAG_PEAK",
    "MESSAGES_INGESTED",
    "NOTIFICATIONS",
    "ORDERS_PLACED",
    "ORDER_FAILURES",
    "OUTBOX_DEAD",
    "OUTBOX_PENDING",
    "PARSE_RESULTS",
    "POSITIONS_OPEN",
    "POSITIONS_UNPROTECTED",
    "RECONCILES",
    "RECONCILE_DRIFT",
    "REGISTRY",
    "SIGNALS_DENIED",
    "TASK_RESTARTS",
    "TASK_UP",
    "describe_build",
    "start_metrics_server",
    "stop_metrics_server",
    "value_of",
]
