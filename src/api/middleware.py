"""Per-request plumbing that every handler and every log line depends on.

One correlation id is bound for the duration of a request, so the log lines a
handler emits, the error envelope it may return, and the header the client can
read all carry the same value. That is what makes "it failed, here is the id"
a complete bug report.

The id is accepted from the client when it offers one, because the Mini App mints
one per user action: a tap that fans out into three requests should be one thread
in the log, not three. It is validated before it is trusted -- a correlation id
is written into log files, and an unbounded string from a webview is not.

**It is bound in two places, and that is not redundancy.** The ``ContextVar`` is
what structlog's processor reads, so every log line inside the request gets the
id without being passed it. ``request.state`` is what the *error handlers* read,
because they run outside this middleware: Starlette's ``ServerErrorMiddleware``
is the outermost layer, so by the time an unhandled exception reaches the handler
that turns it into a 500, this middleware's ``finally`` has already unwound and
the ``ContextVar`` is gone. A 500 is the single response where the id matters
most, and reading it off the request is what keeps it there.
"""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response

from src.config.logging import get_logger
from src.observability import metrics
from src.observability.logging_ctx import correlation_id as correlation_ctx
from src.observability.logging_ctx import new_correlation_id

log = get_logger(__name__)

HEADER = "X-Correlation-Id"

#: Hex, dashes, 8 to 64 characters. Wide enough for a uuid4 with or without its
#: dashes, narrow enough that nothing else gets into a log line.
_SAFE_ID = re.compile(r"^[0-9a-fA-F-]{8,64}$")

#: Paths that are noise in the access log: the container health check runs every
#: few seconds and says the same thing every time.
_QUIET = frozenset({"/health", "/api/v1/health"})


def _incoming_id(request: Request) -> str:
    offered = request.headers.get(HEADER, "")
    return offered if _SAFE_ID.match(offered) else new_correlation_id()


def correlation_of(request: Request) -> str | None:
    """The id bound to this request, whether or not the ``ContextVar`` survives."""
    stored = getattr(request.state, "correlation_id", None)
    return stored if isinstance(stored, str) else correlation_ctx.get()


def _route_of(request: Request) -> str:
    """The route *template*, never the URL that was asked for.

    ``/api/v1/trades/41`` and ``/api/v1/trades/42`` are the same route and one
    metric; as raw paths they are two time series, and a crawler hitting the SPA
    catch-all would mint a new one per URL until the scrape fell over. Starlette
    puts the matched route in the scope during routing, so this is only readable
    *after* the handler has run.

    Unmatched paths -- a 404 before routing resolved anything -- collapse to one
    bucket rather than being labelled with whatever was typed.
    """
    route = request.scope.get("route")
    template = getattr(route, "path", None)
    return template if isinstance(template, str) else "unmatched"


def install(app: FastAPI) -> None:
    """Attach the middleware. Called once, by :func:`src.api.app.create_app`."""

    @app.middleware("http")
    async def correlate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        cid = _incoming_id(request)
        request.state.correlation_id = cid
        token = correlation_ctx.set(cid)
        started = time.perf_counter()

        # Nested rather than try/finally around everything: the logging below has
        # to run while the ContextVar is still set, or the access log loses the
        # id it exists to carry -- and the reset still has to be unconditional.
        try:
            try:
                response = await call_next(request)
            except BaseException:
                # Logged here rather than in the 500 handler, because here the
                # context is still bound and the duration is still known. The
                # exception then goes up to be turned into an envelope.
                elapsed = time.perf_counter() - started
                route = _route_of(request)
                metrics.HTTP_LATENCY.labels(method=request.method, route=route).observe(elapsed)
                # Counted as a 500 here rather than left uncounted: the envelope
                # the error handler is about to build is a 500, and a request
                # that is missing from the count is the one worth seeing.
                metrics.HTTP_REQUESTS.labels(method=request.method, route=route, status="500").inc()
                log.warning(
                    "api.failed",
                    method=request.method,
                    path=request.url.path,
                    ms=round(elapsed * 1000, 1),
                )
                raise

            elapsed = time.perf_counter() - started
            route = _route_of(request)
            metrics.HTTP_LATENCY.labels(method=request.method, route=route).observe(elapsed)
            metrics.HTTP_REQUESTS.labels(
                method=request.method, route=route, status=str(response.status_code)
            ).inc()

            elapsed_ms = round(elapsed * 1000, 1)
            response.headers[HEADER] = cid
            # Server-Timing is read by the browser's own devtools panel, which
            # makes "the app feels slow" answerable without adding
            # instrumentation later.
            response.headers["Server-Timing"] = f"app;dur={elapsed_ms}"

            if request.url.path not in _QUIET:
                log.info(
                    "api.request",
                    method=request.method,
                    path=request.url.path,
                    status=response.status_code,
                    ms=elapsed_ms,
                )
            return response
        finally:
            correlation_ctx.reset(token)


__all__ = ["HEADER", "correlation_of", "install"]
