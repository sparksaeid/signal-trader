"""Entry point."""

from __future__ import annotations

import asyncio
import sys

from src.config.settings import get_settings
from src.runtime.dns import install_system_resolver
from src.runtime.platform import PlatformApplication


async def amain() -> int:
    # Before anything opens a session. c-ares cannot reach a DNS server from
    # the VPS and the operating system's resolver can; see src/runtime/dns.py.
    install_system_resolver()
    app = PlatformApplication.build(get_settings())
    await app.run()
    return 0


def main() -> int:
    try:
        return asyncio.run(amain())
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
