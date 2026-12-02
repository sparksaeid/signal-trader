"""Serve the Mini App and the API, and nothing else.

    uv run python scripts/miniapp_preview.py
    uv run python scripts/miniapp_preview.py --vite http://localhost:5173

A development tool, and deliberately not the application. ``main.py`` starts
seventeen supervised tasks -- the Telethon listener, the exchange streams, the
reconciler, the bot -- because that is what the system is. Reviewing a screen
does not need any of them, and starting them to look at a colour is how a review
turns into an incident.

So this runs the ASGI app on its own. Without ``--db`` the endpoints that need a
database answer 503, which is the same answer they give during the real startup
window before it opens.

``--db`` opens the database and nothing else. Reviewing a screen against real
rows is most of the point of a preview -- an empty dashboard does not tell you
whether the numbers line up -- and opening a connection pool is not starting a
trading system. Nothing here places an order: the executor, the streams and the
Telethon listener all live in ``Application``, which this deliberately does not
build.

**Point the tunnel at this.** ``PUBLIC_BASE_URL`` is what the bot's Launch App
button uses, and a quick Cloudflare tunnel gets a new hostname on every restart,
so the two have to be re-agreed each time the tunnel comes up.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.api.app import create_app
from src.config.logging import configure_logging, force_utf8_stdio
from src.config.settings import get_settings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    # IPv4, deliberately, and the banner below says what to point at it.
    #
    # This machine's IPv6 loopback does not work -- the same fact that made every
    # database connection pay a twenty-one second timeout until ``DATABASE__URL``
    # was moved off ``localhost``. So a server bound to "::" is unreachable here
    # (Windows defaults IPV6_V6ONLY on, so "::" is *not* dual-stack), and a
    # cloudflared told ``--url http://localhost:8080`` resolves ``::1`` first and
    # cannot reach its own origin. Cloudflare answers 530, an error page that
    # names neither the address family nor the port.
    parser.add_argument("--host", default="0.0.0.0")  # noqa: S104 - the tunnel needs it
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument(
        "--vite",
        default=None,
        help="Proxy unmatched paths to a running Vite dev server, for hot reload.",
    )
    parser.add_argument(
        "--db",
        action="store_true",
        help="Open the database, so screens show real rows instead of 503s.",
    )
    args = parser.parse_args()

    force_utf8_stdio()
    settings = get_settings()
    if args.vite:
        settings = settings.model_copy(update={"dev_vite_proxy": args.vite})
    configure_logging(settings)

    app = create_app(settings)

    if args.db:
        # Attached the same way the composition root attaches it, and torn down
        # with the app. `lifespan` rather than a bare `open_database()` call so
        # the engine is disposed on shutdown instead of being left to the
        # garbage collector with a pool of open connections.
        from contextlib import asynccontextmanager

        from src.runtime.db import open_database

        @asynccontextmanager
        async def lifespan(_app):  # type: ignore[no-untyped-def]
            async with open_database(settings) as (_engine, factory):
                _app.state.uow = factory
                yield

        app.router.lifespan_context = lifespan

    built = Path(__file__).resolve().parents[1] / "src/api/static/miniapp/index.html"
    print()
    print(
        f"  Mini App     {'built' if built.is_file() else 'NOT BUILT -- run: cd miniapp && npm run build'}"
    )
    print(f"  design kit   http://localhost:{args.port}/#kit")
    print(f"  public url   {settings.public_base_url}")
    print(f"  API          http://localhost:{args.port}/api/docs")
    print(f"  database     {'open' if args.db else 'not opened (--db for real rows)'}")
    print()
    print("  Point the tunnel at the IPv4 loopback by name, not at 'localhost':")
    print(f"    cloudflared tunnel --url http://127.0.0.1:{args.port}")
    print()

    uvicorn.run(app, host=args.host, port=args.port, log_config=None, access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
