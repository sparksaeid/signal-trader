"""Resolve hostnames through the operating system, not through c-ares.

**The failure this exists for.** On the Windows Server 2016 VPS the service
crash-looped on::

    aiodns.error.DNSError: (11, 'Could not contact DNS servers')
    aiohttp.client_exceptions.ClientConnectorDNSError:
        Cannot connect to host api.telegram.org:443

while, on the same box, in the same interpreter, ``socket.gethostbyname`` and
PowerShell's ``Resolve-DnsName`` both answered instantly and correctly. The
machine's DNS was never broken. Only one of the two resolvers on it was.

**Why there are two.** ``ccxt`` depends on ``aiodns``, so ``aiodns`` is
installed whether or not anything wants it, and aiohttp reads that as consent::

    aiodns_default = hasattr(aiodns.DNSResolver, "getaddrinfo")
    DefaultResolver = AsyncResolver if aiodns_default else ThreadedResolver

``AsyncResolver`` is c-ares. It does not use the operating system's resolver at
all -- it speaks DNS itself, over UDP 53, to servers it discovers by reading the
Windows registry. Two things commonly go wrong with that on a VPS and this box
could be either: the provider filters outbound UDP 53, or c-ares fails to
enumerate the per-adapter DNS servers and ends up querying nothing. Error 11 is
``ARES_ECONNREFUSED``, which is what both look like from inside.

``ThreadedResolver`` calls ``loop.getaddrinfo`` -- the OS resolver, on a thread.
That is the path that already works here, and on Windows it is the more
reliable one in general: it is configured by the same machinery the rest of the
system uses, honours the host file and any split-DNS the provider sets up, and
has no opinions about UDP.

**Why the patch is on ``aiohttp.connector`` and not only on
``aiohttp.resolver``.** ``connector.py`` does ``from .resolver import
DefaultResolver`` at import time, so it holds its own reference. Rebinding
``aiohttp.resolver.DefaultResolver`` alone leaves every ``TCPConnector`` still
constructing an ``AsyncResolver`` -- a patch that appears to work, changes
nothing, and fails in production. Both names are set, and
:func:`install_system_resolver` returns what it actually changed so a test can
assert it rather than assume it.

**Why not pass a resolver instead.** Nothing in this repository constructs an
``aiohttp.ClientSession``. Every one belongs to ``aiogram`` or to ``ccxt``, and
aiogram builds a bare ``TCPConnector`` with no resolver argument, so there is no
seam to pass one through. The default is the only lever, and it is the right
one: it covers libraries added later without anybody remembering this file.

The cost is a thread per in-flight resolution, from the default executor. At
this system's volume -- two hosts, keep-alive connections, and aiohttp's own
DNS cache in front -- that is nothing.
"""

from __future__ import annotations

from src.config.logging import get_logger

log = get_logger(__name__)

#: The module attributes that decide what a connector resolves with. Both, for
#: the import-binding reason in the docstring.
_TARGETS = ("aiohttp.connector", "aiohttp.resolver")


def install_system_resolver() -> tuple[str, ...]:
    """Make ``ThreadedResolver`` the default. Returns the modules changed.

    Call before anything opens a session -- once a ``TCPConnector`` exists it
    has already chosen, and this will not reach back into it.

    Safe to call twice, and safe to call when aiohttp is not installed: it is a
    transitive dependency here rather than a direct one, and a missing import
    should not take the process down over a resolver preference.
    """
    import importlib

    try:
        from aiohttp.resolver import ThreadedResolver
    except ImportError:  # pragma: no cover - aiohttp is always installed here
        log.warning("dns.aiohttp_missing")
        return ()

    changed: list[str] = []
    for name in _TARGETS:
        try:
            module = importlib.import_module(name)
        except ImportError:  # pragma: no cover - both ship with aiohttp
            continue
        if getattr(module, "DefaultResolver", None) is ThreadedResolver:
            continue
        module.DefaultResolver = ThreadedResolver  # type: ignore[attr-defined]
        changed.append(name)

    if changed:
        # Logged at info because it is a real change to how the process reaches
        # the network, and the one line in the log is what makes the next
        # DNS-shaped incident five minutes long instead of an afternoon.
        log.info("dns.system_resolver_installed", modules=changed)
    return tuple(changed)


__all__ = ["install_system_resolver"]
