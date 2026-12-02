"""The resolver swap, which has to reach the binding a connector actually uses.

The VPS crash-looped on ``aiodns.error.DNSError: (11, 'Could not contact DNS
servers')`` while ``socket.gethostbyname`` on the same box answered instantly.
c-ares could not reach a DNS server; the operating system's resolver could.

The trap these tests exist for: ``aiohttp/connector.py`` does
``from .resolver import DefaultResolver`` at import time, so it holds its own
reference. Patching ``aiohttp.resolver.DefaultResolver`` alone looks correct,
passes a naive test, and changes nothing about what a ``TCPConnector`` builds.
"""

from __future__ import annotations

import importlib

import aiohttp.connector
import aiohttp.resolver
import pytest
from aiohttp.resolver import AsyncResolver, ThreadedResolver

from src.runtime.dns import install_system_resolver


@pytest.fixture(autouse=True)
def restore_default_resolver():
    """Put both bindings back. This patch is process-wide by design."""
    before = (aiohttp.connector.DefaultResolver, aiohttp.resolver.DefaultResolver)
    yield
    aiohttp.connector.DefaultResolver, aiohttp.resolver.DefaultResolver = before


def _pretend_c_ares_is_default() -> None:
    """Start from the state the VPS was in.

    aiohttp picks ``AsyncResolver`` whenever ``aiodns`` is importable and has
    ``getaddrinfo`` -- and ``ccxt`` depends on ``aiodns``, so it is installed
    here whether or not anything wants it. Set explicitly rather than assumed,
    so the test asserts the same thing on a machine where it is not.
    """
    aiohttp.connector.DefaultResolver = AsyncResolver
    aiohttp.resolver.DefaultResolver = AsyncResolver


async def test_a_connector_built_afterwards_uses_the_system_resolver() -> None:
    """The assertion that would have caught the production failure.

    Not "the module attribute changed" -- an actual connector, asked what it
    resolves with. That is the only claim worth making.
    """
    _pretend_c_ares_is_default()
    install_system_resolver()

    # Inside a running loop: TCPConnector takes one at construction.
    connector = aiohttp.TCPConnector()
    try:
        assert isinstance(connector._resolver, ThreadedResolver)
    finally:
        # No session owns it, so close it here rather than leaving a warning.
        await connector.close()


async def test_patching_only_the_resolver_module_would_not_have_worked() -> None:
    """The trap, asserted directly, so nobody 'simplifies' the fix back into it.

    This is what the obvious one-line version does. It leaves every connector
    building an ``AsyncResolver`` -- the bug, with a patch on top of it.
    """
    _pretend_c_ares_is_default()
    aiohttp.resolver.DefaultResolver = ThreadedResolver  # the tempting one-liner

    connector = aiohttp.TCPConnector()
    try:
        assert isinstance(connector._resolver, AsyncResolver), (
            "if this fails, aiohttp stopped binding DefaultResolver at import "
            "time and src/runtime/dns.py can be simplified"
        )
    finally:
        await connector.close()


def test_it_reports_what_it_changed() -> None:
    """Returned rather than assumed, so the test above can be about behaviour
    and this one can be about the report the log line is built from."""
    _pretend_c_ares_is_default()
    assert set(install_system_resolver()) == {"aiohttp.connector", "aiohttp.resolver"}


def test_calling_it_twice_changes_nothing_the_second_time() -> None:
    """It runs from three places -- main, the bot factory and the exchange
    factory -- because the operator scripts do not all go through main."""
    _pretend_c_ares_is_default()
    install_system_resolver()

    assert install_system_resolver() == (), "the second call should be a no-op"
    assert aiohttp.connector.DefaultResolver is ThreadedResolver


def test_the_import_binding_this_depends_on_still_exists() -> None:
    """A canary on the aiohttp internal this fix reaches into.

    If a future aiohttp resolves ``DefaultResolver`` at call time instead, both
    the patch and the second test above become dead weight, and this says so
    rather than leaving the reason buried in a docstring.
    """
    source = importlib.import_module("aiohttp.connector").__file__
    assert source is not None
    with open(source, encoding="utf-8") as handle:
        text = handle.read()

    assert "from .resolver import DefaultResolver" in text
    assert "DefaultResolver(loop=" in text
