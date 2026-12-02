"""Verifying that a Mini App really was opened from inside Telegram.

``Telegram.WebApp.initData`` is a query string the client hands us, signed by
Telegram with a key derived from the bot token. Verifying it is the entire
authentication story for this app: there is no password, no OAuth, and no
account to create. Which means every detail below is load-bearing.

**The key is derived, not the token.** ``secret = HMAC_SHA256("WebAppData",
BOT_TOKEN)`` -- note the argument order, which is backwards from the intuitive
one: the *literal string* is the key and the *token* is the message. Getting it
the other way round produces a hash that never matches, and the failure looks
identical to a forged payload.

**Every received field is signed except ``hash``.** In particular ``signature``
is, even though it belongs to Telegram's separate Ed25519 scheme -- it arrives
in the same query string and the bot-token HMAC covers it. Leaving it out was
this module's one production bug: correct-looking, self-consistent with its own
test helper, and fatal against any client new enough to send the field.

**The comparison is constant time.** A signature check that returns early on the
first wrong byte leaks the correct signature one byte at a time to anyone willing
to make enough requests. ``compare_digest`` is the whole fix and costs nothing.

**Age is checked, because a valid signature is valid forever.** ``initData`` does
not expire on Telegram's side. Without a freshness window, one captured string --
from a screenshot, a shared debug log, a proxy that kept request bodies -- is a
permanent credential. Five minutes is Telegram's own recommendation and is
generous for a form submission.

**And the user has to be the owner.** The signature proves the payload came from
Telegram, not that it came from the person this system belongs to. Anyone who
opens the bot gets a validly signed ``initData`` of their own; the owner check is
what makes that useless. It is the same fail-closed rule as
:mod:`src.bot.security`, and for the same reason: with no owner configured,
nobody is the owner.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qsl

#: One day -- the default of Telegram's own ``init-data-node`` validator.
#:
#: **It was five minutes, and that broke every session longer than fifteen.**
#: Telegram signs ``initData`` once, when the panel opens, and never again while
#: it stays open. The session token lasts fifteen minutes, and re-signing in on
#: expiry sends that same string -- by then twenty minutes old, refused as stale.
#: So a Mini App left open past a quarter of an hour answered every request with
#: "that did not load" until it was closed and reopened, which is exactly the
#: complaint the owner made.
#:
#: The token is now slid forward while it is still valid (``POST /auth/refresh``),
#: so a live session never needs this string again. This window is what is left:
#: a phone that slept through the token's expiry wakes up and signs in again
#: without being told to reopen anything. The owner check still applies, so a
#: captured string is worth nothing to anyone but the owner, for a day.
MAX_AGE_SECONDS = 86_400

#: The literal from Telegram's specification. Not a secret -- it is the *key*
#: that turns the bot token into the signing secret, and it is published.
_SALT = b"WebAppData"

#: The only field left out of the check string.
#:
#: **``signature`` is NOT excluded, and assuming it was is what broke this.**
#: Telegram added ``signature`` to ``initData`` in Bot API 8.0 for *third-party*
#: validation, which is a separate Ed25519 scheme with its own check string. It
#: is easy to read that as "``signature`` belongs to the other scheme, so leave
#: it out of this one" -- but for the bot-token HMAC, ``signature`` is simply
#: another received field and it is signed like every other. Dropping it changed
#: the check string, so every genuine payload from a client new enough to send
#: one failed as ``bad_signature``, which is indistinguishable from a forgery.
#:
#: aiogram's ``check_webapp_signature`` pops ``hash`` and nothing else, and
#: ``test_we_agree_with_aiogram`` holds this to that.
_NOT_IN_CHECK_STRING = frozenset({"hash"})


class InitDataError(Exception):
    """``initData`` that cannot be trusted, and why.

    ``reason`` is a short stable token for the log and the audit row. It is never
    shown to the caller: telling an attacker whether the signature or the age
    failed is free information, and the owner sees one sentence either way.
    """

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class TelegramUser:
    """The ``user`` object out of a verified payload."""

    id: int
    first_name: str | None = None
    last_name: str | None = None
    username: str | None = None
    language_code: str | None = None
    is_premium: bool = False
    photo_url: str | None = None


@dataclass(frozen=True, slots=True)
class InitData:
    """A verified payload. Constructing one is the proof; there is no unchecked path."""

    user: TelegramUser
    auth_date: dt.datetime
    query_id: str | None = None
    chat_type: str | None = None
    start_param: str | None = None
    raw: dict[str, str] = None  # type: ignore[assignment]


def _check_string(fields: dict[str, str]) -> str:
    """The signed representation: ``k=v`` lines, sorted by key, newline joined."""
    return "\n".join(
        f"{key}={fields[key]}" for key in sorted(fields) if key not in _NOT_IN_CHECK_STRING
    )


def _expected_hash(fields: dict[str, str], bot_token: str) -> str:
    secret = hmac.new(_SALT, bot_token.encode(), hashlib.sha256).digest()
    return hmac.new(secret, _check_string(fields).encode(), hashlib.sha256).hexdigest()


def verify(
    init_data: str,
    *,
    bot_token: str,
    owner_telegram_id: int | None = None,
    require_owner: bool = True,
    now: dt.datetime | None = None,
    max_age_seconds: int = MAX_AGE_SECONDS,
) -> InitData:
    """Verify a raw ``initData`` string, or raise :class:`InitDataError`.

    Returns only for a payload that is correctly signed, fresh, and -- when
    ``require_owner`` is true -- belongs to the configured owner. In the
    multi-tenant platform the router calls with ``require_owner=False``: the
    signature proves Telegram issued the payload, and the user row is resolved
    from the verified id. The single-owner compatibility path keeps the old
    fail-closed behaviour.
    """
    if not bot_token:
        # Refusing rather than failing the comparison: without a token every
        # signature is wrong, and "wrong signature" would be a misleading answer
        # to "the server is not configured".
        raise InitDataError("no_bot_token")
    if not init_data:
        raise InitDataError("empty")

    # ``strict_parsing`` so a malformed pair is an error rather than a silently
    # dropped field -- a dropped field changes the check string, and a check
    # string we did not intend is not one we can reason about.
    try:
        pairs = parse_qsl(init_data, strict_parsing=True, keep_blank_values=True)
    except ValueError as exc:
        raise InitDataError("malformed") from exc

    fields = dict(pairs)
    if len(fields) != len(pairs):
        # A repeated key would let a forger append a second `user=` that
        # `dict()` keeps and the check string does not describe.
        raise InitDataError("duplicate_field")

    signature = fields.get("hash")
    if not signature:
        raise InitDataError("no_hash")

    if not hmac.compare_digest(signature, _expected_hash(fields, bot_token)):
        raise InitDataError("bad_signature")

    # -- everything below this line is verified data ------------------------

    raw_auth_date = fields.get("auth_date", "")
    if not raw_auth_date.isdigit():
        raise InitDataError("bad_auth_date")
    auth_date = dt.datetime.fromtimestamp(int(raw_auth_date), tz=dt.UTC)

    moment = now or dt.datetime.now(dt.UTC)
    age = (moment - auth_date).total_seconds()
    if age > max_age_seconds:
        raise InitDataError("expired")
    # A payload from the future is a clock problem or a forgery attempt; either
    # way it is not something to accept. One minute of tolerance covers ordinary
    # drift between a phone and a server.
    if age < -60:
        raise InitDataError("from_the_future")

    try:
        user_json: Any = json.loads(fields.get("user", ""))
    except (ValueError, TypeError) as exc:
        raise InitDataError("no_user") from exc
    if not isinstance(user_json, dict) or not isinstance(user_json.get("id"), int):
        raise InitDataError("no_user")

    user_id = int(user_json["id"])
    if require_owner:
        if owner_telegram_id is None:
            # Fail closed. An unconfigured owner means nobody is the owner -- the
            # same rule as the bot's router filter, and the same reason: the
            # alternative is an app that lets in whoever opens it first.
            raise InitDataError("no_owner_configured")
        if user_id != owner_telegram_id:
            raise InitDataError("not_the_owner")

    return InitData(
        user=TelegramUser(
            id=user_id,
            first_name=user_json.get("first_name"),
            last_name=user_json.get("last_name"),
            username=user_json.get("username"),
            language_code=user_json.get("language_code"),
            is_premium=bool(user_json.get("is_premium", False)),
            photo_url=user_json.get("photo_url"),
        ),
        auth_date=auth_date,
        query_id=fields.get("query_id"),
        chat_type=fields.get("chat_type"),
        start_param=fields.get("start_param"),
        raw=fields,
    )


def sign(fields: dict[str, str], *, bot_token: str) -> str:
    """Produce a signed ``initData`` string. **For tests only.**

    Kept next to :func:`verify` rather than in the test suite so that the two
    cannot drift: a test helper that builds the check string its own way would
    pass while the real verifier was broken.
    """
    payload = {key: value for key, value in fields.items() if key not in _NOT_IN_CHECK_STRING}
    signature = _expected_hash(payload, bot_token)
    from urllib.parse import urlencode

    return urlencode({**payload, "hash": signature})


__all__ = [
    "MAX_AGE_SECONDS",
    "InitData",
    "InitDataError",
    "TelegramUser",
    "sign",
    "verify",
]
