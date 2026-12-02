"""Set an LLM provider key in ``.env`` without it ever being displayed.

    uv run python scripts/set_llm_key.py
    uv run python scripts/set_llm_key.py --provider groq

The key is read with :func:`getpass.getpass`, so it never appears on screen,
never enters shell history, and never shows up in the process list the way
``export GROQ_API_KEY=...`` or a ``--key`` flag would.

This exists because the same accident has now happened three times on this
project: a live credential was pasted into a chat window. Twice it was an
exchange key, once a Telegram session string. None of those were careless
users -- they were the natural consequence of a tool that *showed* the secret
and then asked for it back. The fix is the same one used by
``login_telethon.py``: make the value impossible to see, so there is nothing to
copy.

Rotating a key that has been exposed is cheap. Discovering later that someone
else has been using it is not.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import pathlib
import sys

from src.config.logging import force_utf8_stdio
from src.config.settings import get_settings
from src.net.http import make_async_client

#: Which env var holds the key for each provider, and where to verify it.
PROVIDERS: dict[str, tuple[str, str]] = {
    "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1/models"),
    "gemini": ("GEMINI_API_KEY", ""),
    "openai_compat": ("OPENAI_COMPAT_API_KEY", ""),
}


def write_to_env(key: str, value: str, env_path: pathlib.Path) -> str:
    """Set ``key`` in ``.env``, replacing any existing value.

    Rewrites in place rather than appending: two lines with the same key means
    the winner depends on the parser, and the loser is a stale credential that
    quietly still works.
    """
    line = f"{key}={value}"
    if not env_path.exists():
        env_path.write_text(line + "\n", encoding="utf-8")
        return "created"

    lines = env_path.read_text(encoding="utf-8").splitlines()
    for index, existing in enumerate(lines):
        stripped = existing.strip()
        if stripped.startswith(f"{key}=") or stripped.startswith(f"#{key}="):
            lines[index] = line
            env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return "updated"

    lines.append(line)
    env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return "appended"


async def verify(provider: str, value: str) -> str:
    """Ask the provider whether the key works, without printing it."""
    _, probe_url = PROVIDERS[provider]
    if not probe_url:
        return "not verified (no probe endpoint for this provider)"

    settings = get_settings()
    try:
        async with make_async_client(settings, "llm", timeout=30.0) as client:
            response = await client.get(probe_url, headers={"Authorization": f"Bearer {value}"})
    except Exception as exc:
        return f"could not reach the provider: {type(exc).__name__}"

    if response.status_code == 200:
        models = sorted(model["id"] for model in response.json().get("data", []))
        return f"accepted -- {len(models)} models available"
    if response.status_code in (401, 403):
        return f"REJECTED ({response.status_code}) -- the key is not valid"
    return f"unexpected status {response.status_code}"


async def run(args: argparse.Namespace, value: str) -> int:
    env_var, _ = PROVIDERS[args.provider]
    env_path = pathlib.Path.cwd() / ".env"

    print("\n  Checking the key with the provider...")
    verdict = await verify(args.provider, value)
    print(f"  {verdict}")

    if "REJECTED" in verdict and not args.force:
        print("\n  Not writing a key the provider refused. Re-run with --force to")
        print("  write it anyway (useful if you are offline or behind a blocked proxy).")
        return 1

    action = write_to_env(env_var, value, env_path)
    print(f"\n  {env_var} {action}. Length {len(value)} characters, not shown on purpose.")
    print("\n  If the old key was ever exposed, revoke it in the provider's console")
    print("  now -- writing a new one here does not disable the old one.")
    return 0


def main() -> int:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--provider",
        choices=sorted(PROVIDERS),
        default="groq",
        help="which provider's key to set (default: groq)",
    )
    parser.add_argument(
        "--force", action="store_true", help="write the key even if the provider rejected it"
    )
    args = parser.parse_args()
    env_var, _ = PROVIDERS[args.provider]

    # Prompted before the loop starts, not inside it. getpass is blocking I/O;
    # nothing else shares this loop so it would have been harmless, but "never
    # block the event loop" is a rule this project enforces in tests, and a
    # script is a poor place to keep a quiet exception to it.
    print(f"\n  Setting {env_var} in {pathlib.Path.cwd() / '.env'}")
    print("  Paste the key and press Enter. It will not be echoed.\n")
    value = getpass.getpass(f"  {env_var}: ").strip()
    if not value:
        print("\n  Nothing entered; leaving .env untouched.")
        return 1

    return asyncio.run(run(args, value))


if __name__ == "__main__":
    sys.exit(main())
