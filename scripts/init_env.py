"""Write the server's ``.env``, generating what can be generated.

    uv run --no-dev python scripts/init_env.py
    uv run --no-dev python scripts/init_env.py --check     # report, write nothing

**Why this is a script and not a paragraph of instructions.** There are fifteen
values to set, four of them are nested with a double underscore, three should be
random and one of those three is unrecoverable if it is lost. A typo in any of
them surfaces two steps later as a startup failure that names something else.
The template is the source of truth: this reads ``.env.example``, keeps every
comment in it, and only substitutes values -- so a variable added to the
template appears here the next time somebody runs it.

**The master key is generated and never printed.** It envelope-encrypts every
exchange API secret at rest, so it must be backed up somewhere other than this
machine -- and the way to do that is to open ``.env`` and copy the line, not to
have it scroll past in a terminal that may be an RDP session, a screen share or
a chat window. That is the same rule ``login_telethon.py`` and
``set_llm_key.py`` already follow, and it exists because a live credential has
been pasted into a chat on this project three times.

**It refuses to overwrite an existing .env.** Rewriting one on the server would
mint a new master key over the old one, and every exchange credential in the
database would become undecryptable ciphertext. ``--force`` is available and
says so in as many words.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import pathlib
import secrets
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from src.config.logging import force_utf8_stdio

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / ".env.example"
TARGET = ROOT / ".env"

#: Written without asking. Two are session secrets that only have to be
#: unguessable; the third is the master key, which is also unrecoverable.
GENERATED = {
    "SST_MASTER_KEY": lambda: base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    "JWT_SECRET": lambda: secrets.token_urlsafe(48),
    "TELEGRAM_WEBHOOK_SECRET": lambda: secrets.token_urlsafe(32),
}

#: What a production box should differ on, versus the template's dev defaults.
#: Each one is a decision rather than a preference, so each carries its reason.
PROD = {
    "APP_ENV": "prod",
    "APP_DEBUG": "false",
    "LOG_FORMAT": "json",
    # BingX answers this box directly; the proxy exists for a censored dev
    # network and would be an unnecessary hop and an unnecessary dependency.
    "PROXY__ENABLED": "false",
    "PROXY__URL": "",
    # One core. Fifteen connections is more concurrency than there is anything
    # to do with, and each one costs memory the app needs more.
    "DATABASE__POOL_SIZE": "5",
    "DATABASE__MAX_OVERFLOW": "2",
    # Stays false until the demo account has been watched for a while. Turning
    # it on is a decision, not a step in an install.
    "TRADING__LIVE_ENABLED": "false",
}


class Ask:
    """One value a human has to supply."""

    def __init__(
        self, key: str, prompt: str, *, secret: bool = False, default: str = "", note: str = ""
    ) -> None:
        self.key = key
        self.prompt = prompt
        self.secret = secret
        self.default = default
        self.note = note

    def read(self) -> str:
        if self.note:
            print(f"    {self.note}")
        label = f"  {self.prompt}"
        if self.default:
            label += f" [{self.default}]"
        label += ": "
        value = getpass.getpass(label) if self.secret else input(label)
        return value.strip() or self.default


QUESTIONS = [
    Ask(
        "OWNER_TELEGRAM_ID",
        "Owner Telegram numeric id",
        note="The CLIENT's id, not yours -- the Mini App rejects every other one. From @userinfobot.",
    ),
    Ask(
        "TELEGRAM_BOT_TOKEN",
        "Bot token from BotFather",
        secret=True,
        note="Not shown as you type.",
    ),
    Ask("TELEGRAM_BOT_USERNAME", "Bot username, without the @"),
    Ask(
        "TELEGRAM_API_ID",
        "Telegram api_id",
        note="From my.telegram.org, on the client's account. Reads the signal channels.",
    ),
    Ask("TELEGRAM_API_HASH", "Telegram api_hash", secret=True),
    Ask(
        "PUBLIC_BASE_URL",
        "Public HTTPS origin",
        default="https://shahpasand.duckdns.org",
        note="What BotFather is given, and what Caddy serves.",
    ),
    Ask("_DB_USER", "PostgreSQL user", default="sst"),
    Ask("_DB_PASSWORD", "PostgreSQL password for that user", secret=True),
    Ask("_DB_NAME", "PostgreSQL database", default="sst"),
]


def substitute(template: str, values: dict[str, str]) -> str:
    """Replace values in the template, leaving every comment where it is.

    Line-oriented on purpose: the template is the documentation for these
    settings, and a writer that emitted only the keys would produce a ``.env``
    that nobody could read six months from now.
    """
    out: list[str] = []
    for line in template.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            out.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in values:
            # Trailing comments on a value line would become part of the value.
            out.append(f"{key}={values[key]}")
        else:
            out.append(line)
    return "\n".join(out) + "\n"


def report() -> int:
    """What is still missing, without writing anything."""
    from src.config.settings import get_settings

    if not TARGET.exists():
        print(f"No .env at {TARGET}. Run this script without --check to write one.")
        return 1

    missing = get_settings().missing_for_full_boot()
    if not missing:
        print("Every value needed for a full boot is set.")
        return 0

    print("Still missing:")
    for name in missing:
        hint = ""
        if name == "TELETHON_SESSION_STRING":
            hint = "  <- expected: written by scripts/login_telethon.py"
        print(f"  {name}{hint}")
    return 1


def main() -> None:
    force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="report what is missing, write nothing"
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="overwrite an existing .env, MINTING A NEW MASTER KEY (see below)",
    )
    args = parser.parse_args()

    if args.check:
        raise SystemExit(report())

    if TARGET.exists() and not args.force:
        raise SystemExit(
            f"{TARGET} already exists.\n\n"
            "  Refusing to overwrite it. The file holds SST_MASTER_KEY, and writing a\n"
            "  new one over it turns every exchange credential in the database into\n"
            "  ciphertext nothing can decrypt.\n\n"
            "  To edit a value, open the file. To start over on a database you do not\n"
            "  mind re-keying, pass --force."
        )

    if not TEMPLATE.exists():
        raise SystemExit(f"{TEMPLATE} is missing -- this is not a complete checkout.")

    print("Writing .env for a production box.\n")
    print("Blank answers take the default shown in brackets.\n")

    values = dict(PROD)
    answers: dict[str, str] = {}
    for question in QUESTIONS:
        answers[question.key] = question.read()
    print()

    for key, value in answers.items():
        if not key.startswith("_"):
            values[key] = value

    # Assembled here rather than asked for whole: a DSN typed by hand is a DSN
    # with the password in shell history and the driver prefix left off.
    from urllib.parse import quote

    values["DATABASE__URL"] = (
        f"postgresql+asyncpg://{quote(answers['_DB_USER'])}:"
        f"{quote(answers['_DB_PASSWORD'])}@127.0.0.1:5432/{quote(answers['_DB_NAME'])}"
    )

    for key, generate in GENERATED.items():
        values[key] = generate()

    TARGET.write_text(substitute(TEMPLATE.read_text(encoding="utf-8"), values), encoding="utf-8")

    print(f"==> wrote {TARGET}")
    print()
    print("  BACK UP THE MASTER KEY, somewhere other than this server.")
    print()
    print("  Open .env, find the SST_MASTER_KEY= line, and copy it into a password")
    print("  manager. It is not printed here on purpose: this terminal may be an RDP")
    print("  session or a screen share, and a key that scrolls past is a key that gets")
    print("  pasted somewhere. Do not send it to anyone, in any chat.")
    print()
    print("  If it is lost, every stored exchange API key must be entered again.")
    print()
    print("Still to do, in order:")
    print("  1. uv run --no-dev python scripts/set_llm_key.py     (the signal parser)")
    print("  2. uv run --no-dev alembic upgrade head")
    print("  3. uv run --no-dev python scripts/seed.py")
    print("  4. uv run --no-dev python scripts/login_telethon.py  (needs the phone code)")
    print()
    print("Check progress at any point with:  python scripts/init_env.py --check")


if __name__ == "__main__":
    main()
