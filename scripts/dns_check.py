"""Which resolver can reach a DNS server from this machine.

    uv run --no-dev python scripts/dns_check.py

Written for a VPS that crash-looped on ``aiodns.error.DNSError: (11, 'Could not
contact DNS servers')`` while ``socket.gethostbyname`` on the same box answered
instantly. There are two resolvers in this process and only one of them was
broken, which is not a distinction the crash makes.

It tries each hostname three ways:

* ``socket.getaddrinfo`` -- the operating system's resolver, which is what
  ``ThreadedResolver`` uses and what PowerShell's ``Resolve-DnsName`` uses.
* ``aiohttp``'s ``AsyncResolver`` -- c-ares, which speaks DNS itself over UDP 53
  to servers it discovers by reading the Windows registry.
* ``aiohttp``'s ``ThreadedResolver`` -- the one this project now installs.

If the first and third pass and the second fails, that is the whole diagnosis:
outbound UDP 53 is filtered, or c-ares cannot enumerate this box's DNS servers,
and :mod:`src.runtime.dns` is already the fix. If all three fail, the machine
genuinely cannot resolve and this is not a Python problem.

Run it before and after a deployment that changes anything about the network.
"""

from __future__ import annotations

import asyncio
import pathlib
import socket
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from src.config.logging import force_utf8_stdio

#: Every host this system actually has to reach, plus one control. The control
#: is first: if a name this famous fails, nothing below it is informative.
HOSTS = (
    "one.one.one.one",
    "api.telegram.org",
    "open-api.bingx.com",
    "api.groq.com",
    "openrouter.ai",
)


def system_resolve(host: str) -> str:
    """What ``ThreadedResolver`` ends up calling, and what Windows uses."""
    infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    return infos[0][4][0]


async def _via(resolver_cls, host: str) -> str:
    resolver = resolver_cls()
    try:
        hosts = await resolver.resolve(host, 443, family=socket.AF_INET)
        return hosts[0]["host"]
    finally:
        await resolver.close()


async def main() -> int:
    force_utf8_stdio()

    from aiohttp.resolver import AsyncResolver, ThreadedResolver

    try:
        import aiodns  # noqa: F401

        c_ares = "installed"
    except ImportError:
        c_ares = "not installed"

    import aiohttp.connector

    print(f"aiodns:            {c_ares}")
    print(f"aiohttp default:   {aiohttp.connector.DefaultResolver.__name__}")
    print()

    width = max(len(host) for host in HOSTS)
    print(f"{'host':<{width}}  {'OS':<17}  {'c-ares':<30}  {'threaded':<17}")
    print("-" * (width + 72))

    failures = {"os": 0, "c-ares": 0, "threaded": 0}
    for host in HOSTS:
        row = [f"{host:<{width}}"]

        try:
            row.append(f"{system_resolve(host):<17}")
        except Exception as exc:
            failures["os"] += 1
            row.append(f"{type(exc).__name__:<17}")

        for label, cls, pad in (
            ("c-ares", AsyncResolver, 30),
            ("threaded", ThreadedResolver, 17),
        ):
            try:
                row.append(f"{await _via(cls, host):<{pad}}")
            except Exception as exc:
                failures[label] += 1
                # aiodns puts its numeric code in the message and that is the
                # part worth seeing -- 11 is ARES_ECONNREFUSED, which is what
                # both a filtered UDP 53 and an empty server list look like.
                detail = str(exc) or type(exc).__name__
                row.append(f"{detail[:pad]:<{pad}}")

        print("  ".join(row))

    print()
    total = len(HOSTS)
    if failures["c-ares"] and not failures["threaded"]:
        print("c-ares cannot reach a DNS server from this box; the OS resolver can.")
        print("That is what src/runtime/dns.py exists for, and it is already applied")
        print("to the bot and the exchange clients. Nothing further to do.")
        return 0
    if failures["threaded"] == total and failures["os"] == total:
        print("Nothing resolves here. This is not a Python problem -- check the")
        print("adapter's DNS servers and whether this box has a route out at all.")
        return 1
    if not any(failures.values()):
        print("Both resolvers work. If the service is still failing on DNS, the")
        print("failure is somewhere else and this rules this out.")
        return 0
    print("Mixed result -- read the table. A host that fails everywhere is")
    print("blocked or wrong; a host that fails only under c-ares is the known one.")
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
