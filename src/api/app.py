"""FastAPI application: the Mini App's API and static host.

Deliberately served from the *same origin* as the Mini App bundle, so there is
no CORS surface at all.  In dev, unmatched paths are proxied to the Vite dev
server; in prod they fall through to the built bundle.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from src import __version__
from src.api import errors, middleware
from src.api.hub import Hub
from src.api.routers import (
    accounts,
    admin,
    auth,
    bridge,
    config,
    health,
    llm,
    meta,
    reports,
    signals,
    subscriptions,
    system,
    telegram,
    trades,
    ws,
)
from src.config.logging import get_logger
from src.config.settings import Settings

log = get_logger(__name__)

STATIC_DIR = Path(__file__).parent / "static" / "miniapp"

_PLACEHOLDER = """<!doctype html>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SST</title>
<style>body{font:16px system-ui;padding:2rem;line-height:1.6}code{background:#8883;padding:.1em .4em;border-radius:4px}</style>
<h1>Mini App not built</h1>
<p>Run <code>cd miniapp &amp;&amp; npm ci &amp;&amp; npm run build</code>, or set
<code>DEV_VITE_PROXY=http://localhost:5173</code> and run <code>npm run dev</code>.</p>
<p>API is up: <a href="/health">/health</a></p>
"""


def create_app(settings: Settings) -> FastAPI:
    """Build the ASGI app.

    Called from the composition root at startup, **not** from inside the event
    loop: it touches the filesystem to discover the built Mini App bundle.
    """
    app = FastAPI(
        title="Signal Trader",
        # Sourced rather than typed twice: this said 1.0.0 through the 1.0.1
        # release because nothing forced the two to agree.
        version=__version__,
        docs_url="/api/docs" if not settings.is_prod else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if not settings.is_prod else None,
    )
    app.state.settings = settings
    # One hub per app. Created here rather than by the composition root so
    # that an app built by a test has a working live stream too -- the
    # alternative is a router that behaves differently under test than it
    # does in production, which is the one difference never worth having.
    app.state.hub = Hub()

    # mimetypes initialises lazily by reading mime files (and the Windows
    # registry) the first time guess_type is called -- which would otherwise be
    # inside the first request, blocking the event loop. Warm it here instead.
    mimetypes.init()

    # Order matters: the correlation middleware must be installed before the
    # error handlers, so an envelope built inside a handler can read the id the
    # middleware bound.
    middleware.install(app)
    errors.install(app)

    api = APIRouter(prefix="/api/v1")
    api.include_router(health.router)
    api.include_router(meta.router)
    api.include_router(auth.router)
    api.include_router(subscriptions.router)
    api.include_router(telegram.router)
    api.include_router(admin.router)
    api.include_router(bridge.router)
    api.include_router(system.router)
    api.include_router(trades.router)
    api.include_router(signals.router)
    api.include_router(accounts.router)
    api.include_router(config.router)
    api.include_router(llm.router)
    api.include_router(reports.router)
    api.include_router(ws.router)
    app.include_router(api)
    # Unprefixed alias, so container health checks stay boring.
    app.include_router(health.router)

    _mount_miniapp(app, settings)
    return app


class _ImmutableAssets(StaticFiles):
    """``/assets`` with a year of caching, because every name is a hash.

    Vite writes the content hash into the filename -- ``index-BdJ1cYmE.js`` --
    so a given URL's bytes can never change. Without a ``Cache-Control`` header
    the browser has only ``ETag`` and ``Last-Modified`` to go on, and its
    heuristic freshness for a file modified minutes ago is roughly zero: it
    revalidates. Every launch of the Mini App was therefore five conditional
    round trips to the VPS before the first pixel -- the bundle, the CSS and
    three font faces -- each one a full request over a link that is the slow
    part of this deployment.

    With this, they are asked for once ever. A deploy changes the hashes, so the
    new names miss the cache and the old ones are simply never requested again;
    ``index.html`` stays ``no-store`` so the manifest that names them is always
    fresh. That pair is the whole contract, and getting it backwards -- caching
    the HTML and revalidating the assets -- is the version that breaks a deploy.
    """

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


def _mount_miniapp(app: FastAPI, settings: Settings) -> None:
    assets = STATIC_DIR / "assets"
    if assets.is_dir():
        app.mount("/assets", _ImmutableAssets(directory=assets), name="assets")

    if settings.dev_vite_proxy:
        _mount_vite_proxy(app, settings.dev_vite_proxy)
        return

    # Resolved once, at startup. A stat() per request would be blocking I/O on
    # the event loop, which this codebase refuses to do anywhere.
    # Consequence: build the bundle before starting, or restart after building.
    index = STATIC_DIR / "index.html"
    index_path = index if index.is_file() else None
    if index_path is None:
        log.warning("miniapp.not_built", expected=str(index))

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str) -> Response:
        if index_path is not None:
            return FileResponse(
                index_path,
                # Stated explicitly rather than guessed: index.html must never be
                # cached, or a deploy leaves clients on a stale asset manifest.
                media_type="text/html; charset=utf-8",
                headers={"Cache-Control": "no-store"},
            )
        return HTMLResponse(_PLACEHOLDER, status_code=200)


def _mount_vite_proxy(app: FastAPI, target: str) -> None:
    """Dev only: forward non-API paths to the Vite dev server.

    Keeps everything on one origin so Telegram's Mini App webview, the API and
    the WebSocket all share a single HTTPS tunnel.
    """
    from src.net.http import make_local_client

    base = target.rstrip("/")
    log.info("miniapp.vite_proxy", target=base)

    @app.get("/{full_path:path}", include_in_schema=False)
    async def vite(full_path: str, request: Request) -> Response:
        url = f"{base}/{full_path}"
        headers: dict[str, Any] = {k: v for k, v in request.headers.items() if k.lower() != "host"}
        try:
            async with make_local_client() as client:
                upstream = await client.get(url, params=request.query_params, headers=headers)
        except Exception as exc:
            return PlainTextResponse(f"Vite dev server unreachable at {base}: {exc}", 502)
        excluded = {"content-encoding", "content-length", "transfer-encoding", "connection"}
        return Response(
            content=upstream.content,
            status_code=upstream.status_code,
            headers={k: v for k, v in upstream.headers.items() if k.lower() not in excluded},
            media_type=upstream.headers.get("content-type"),
        )
