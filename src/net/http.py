"""The only place in this codebase that constructs an HTTP client.

Rationale: in the reference projects the proxy was configured in four places
and applied in two -- and the single most censorship-sensitive dependency (the
LLM) got no proxy at all.  Funnelling every client through one factory makes
that class of bug unrepresentable.  ``tests/unit/test_no_stray_http_clients.py``
walks the AST and fails the build if any other module constructs one.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from src.config.settings import Service, Settings

DEFAULT_TIMEOUT = httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=5.0)


def make_async_client(
    settings: Settings,
    service: Service,
    *,
    timeout: httpx.Timeout | float | None = None,
    **kwargs: Any,
) -> httpx.AsyncClient:
    """Build an ``httpx.AsyncClient`` already wired to the right proxy."""
    proxy = settings.proxy.for_(service)
    return httpx.AsyncClient(
        proxy=proxy,
        timeout=timeout or DEFAULT_TIMEOUT,
        follow_redirects=True,
        headers={"User-Agent": "sst/0.1"},
        **kwargs,
    )


def telethon_proxy(settings: Settings) -> dict[str, Any] | None:
    """Proxy in the ``python-socks`` dict form Telethon accepts.

    Passed as a *constructor* argument so it survives every reconnect -- the
    reference dropped its proxy on reconnect and silently went direct.
    ``rdns=True`` resolves DNS proxy-side, which matters when the local resolver
    is the thing being censored.
    """
    url = settings.proxy.for_("telegram")
    if not url:
        return None
    parsed = urlparse(url)
    if not parsed.hostname or not parsed.port:
        raise ValueError(f"proxy URL must include host and port: {url!r}")
    proxy: dict[str, Any] = {
        "proxy_type": (parsed.scheme or "socks5").replace("socks5h", "socks5"),
        "addr": parsed.hostname,
        "port": parsed.port,
        "rdns": True,
    }
    if parsed.username:
        proxy["username"] = parsed.username
        proxy["password"] = parsed.password or ""
    return proxy


def ccxt_proxy_kwargs(settings: Settings) -> dict[str, str]:
    """Proxy fields for a ccxt exchange instance (REST and WebSocket).

    ccxt keeps HTTP and SOCKS on separate attributes, and WS on separate ones
    again -- so a single ``proxies={}`` dict silently misses the WS transport.
    """
    url = settings.proxy.for_("exchanges")
    if not url:
        return {}
    scheme = urlparse(url).scheme
    if scheme.startswith("socks"):
        return {"socksProxy": url, "wsSocksProxy": url}
    return {"httpsProxy": url, "wsProxy": url}


def make_local_client(**kwargs: Any) -> httpx.AsyncClient:
    """Client for loopback traffic (e.g. the Vite dev server). Never proxied."""
    return httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=False, **kwargs)
