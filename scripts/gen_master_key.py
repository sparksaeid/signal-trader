"""Generate SST_MASTER_KEY.

This key envelope-encrypts every exchange API secret at rest. It lives in the
environment and never in the database, which is what makes a stolen dump
useless -- and equally makes a database restore useless without it.

    uv run python scripts/gen_master_key.py

Keep a copy somewhere other than the server.
"""

from __future__ import annotations

import base64
import secrets


def main() -> None:
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    print("SST_MASTER_KEY=" + key)
    print()
    print("Add this to .env. Back it up somewhere other than the server:")
    print("if it is lost, every stored exchange API key must be re-entered.")


if __name__ == "__main__":
    main()
