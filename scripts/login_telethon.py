"""One-time interactive login for the Telegram userbot.

    uv run python scripts/login_telethon.py

Writes ``TELETHON_SESSION_STRING`` **straight into .env** and never prints it.
That is the whole design of this script, and it is a correction of an earlier
version that printed the string to the terminal with a note saying to treat it
like a password. It is not like a password -- it *is* the account, with no second
factor in front of it -- and printing it invited exactly the copy-paste it warned
against. A secret that is never displayed cannot be pasted into a chat window, a
screenshot, or a support ticket.

A string in the environment also beats a ``.session`` file on disk: the reference
project keeps a full account credential in its repository root, one ``git add -A``
away from disaster.

Requires ``TELEGRAM_API_ID`` and ``TELEGRAM_API_HASH`` in ``.env``
(my.telegram.org), and the proxy settings if you are on a censored network.

If a session string is ever exposed, the fix is not to rotate a password -- it is
to open Telegram, go to **Settings -> Devices**, terminate that session, and run
this again.
"""

from __future__ import annotations

import asyncio
import pathlib
import sys

from telethon import TelegramClient
from telethon.sessions import StringSession

from src.config.settings import get_settings
from src.net.http import telethon_proxy

KEY = "TELETHON_SESSION_STRING"


def write_to_env(session_string: str, env_path: pathlib.Path) -> str:
    """Set the key in ``.env``, replacing any existing value.

    Rewrites the file in place rather than appending, so re-running after a
    re-login does not leave two lines with the same key -- where which one wins
    depends on the parser, and the loser is a session that quietly still works.
    """
    line = f"{KEY}={session_string}"
    if not env_path.exists():
        env_path.write_text(line + "\n", encoding="utf-8")
        return "created"

    lines = env_path.read_text(encoding="utf-8").splitlines()
    replaced = False
    for index, existing in enumerate(lines):
        if existing.strip().startswith(f"{KEY}=") or existing.strip().startswith(f"#{KEY}="):
            lines[index] = line
            replaced = True
            break
    if not replaced:
        lines.append(line)

    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return "updated" if replaced else "appended"


async def main() -> int:
    settings = get_settings()
    if not settings.telegram_api_id or not settings.telegram_api_hash:
        print("TELEGRAM_API_ID and TELEGRAM_API_HASH must be set in .env")
        print("Get them from https://my.telegram.org -> API development tools")
        return 1

    env_path = pathlib.Path.cwd() / ".env"
    proxy = telethon_proxy(settings)
    print(f"proxy: {proxy or 'direct'}")

    client = TelegramClient(
        StringSession(),
        settings.telegram_api_id,
        settings.telegram_api_hash.get_secret_value(),
        proxy=proxy,
    )
    async with client:
        me = await client.get_me()
        session_string = client.session.save()

    action = write_to_env(session_string, env_path)

    print()
    print(f"  Signed in as: {me.first_name} (@{me.username}) id={me.id}")
    print(f"  {KEY} {action} in {env_path}")
    print(f"  length {len(session_string)} characters, not shown on purpose.")
    print()
    print("  It is not displayed because it is not like a password -- it IS the")
    print("  account, with nothing in front of it. Do not copy it anywhere.")
    print()
    print("  If it ever leaks: Telegram -> Settings -> Devices -> terminate that")
    print("  session, then run this script again.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
