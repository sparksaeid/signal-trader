"""Verifying ``initData`` is the entire authentication story, so it gets the tests.

There is no password here, no OAuth, and no account to create. A forged or
replayed ``initData`` that verifies is a stranger holding a session token for
somebody's trading account. Every branch below is a way that could happen.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

from src.security.initdata import InitDataError, sign, verify

pytestmark = pytest.mark.unit

BOT_TOKEN = "8830977880:AAExampleTokenForTestsOnlyNotReal"
OWNER = 8830977880
STRANGER = 12345678

NOW = dt.datetime(2026, 8, 29, 12, 0, tzinfo=dt.UTC)


def make(
    *,
    user_id: int = OWNER,
    at: dt.datetime | None = None,
    token: str = BOT_TOKEN,
    **extra: str,
) -> str:
    moment = at or NOW
    fields = {
        "auth_date": str(int(moment.timestamp())),
        "query_id": "AAF_test",
        "user": json.dumps(
            {"id": user_id, "first_name": "Saeid", "username": "saeid", "language_code": "fa"},
            separators=(",", ":"),
        ),
        **extra,
    }
    return sign(fields, bot_token=token)


def check(init_data: str, **kwargs: object) -> object:
    return verify(
        init_data,
        bot_token=str(kwargs.pop("bot_token", BOT_TOKEN)),
        owner_telegram_id=kwargs.pop("owner", OWNER),  # type: ignore[arg-type]
        now=kwargs.pop("now", NOW),  # type: ignore[arg-type]
        **kwargs,  # type: ignore[arg-type]
    )


# ---------------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------------


def test_a_genuine_payload_verifies_and_carries_the_user() -> None:
    result = check(make())
    assert result.user.id == OWNER  # type: ignore[attr-defined]
    assert result.user.username == "saeid"  # type: ignore[attr-defined]
    assert result.query_id == "AAF_test"  # type: ignore[attr-defined]


def test_unicode_and_reserved_characters_survive_the_round_trip() -> None:
    """A Persian first name must not break the check string."""
    fields = {
        "auth_date": str(int(NOW.timestamp())),
        "user": json.dumps({"id": OWNER, "first_name": "سعید"}, ensure_ascii=False),
    }
    result = check(sign(fields, bot_token=BOT_TOKEN))
    assert result.user.first_name == "سعید"  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Forgery
# ---------------------------------------------------------------------------


def test_a_tampered_field_is_refused() -> None:
    """The point of the signature: change anything and it stops verifying."""
    genuine = make()
    tampered = genuine.replace("Saeid", "Ahmad")
    assert tampered != genuine
    with pytest.raises(InitDataError) as caught:
        check(tampered)
    assert caught.value.reason == "bad_signature"


def test_a_payload_signed_with_another_token_is_refused() -> None:
    with pytest.raises(InitDataError, match="bad_signature"):
        check(make(token="9999999999:AnotherBotEntirely"))


def test_a_payload_with_no_hash_is_refused() -> None:
    with pytest.raises(InitDataError, match="no_hash"):
        check("auth_date=1&user=%7B%22id%22%3A1%7D")


def test_a_repeated_field_is_refused() -> None:
    """``dict()`` keeps the last one; the check string described the first.

    Without this, a forger appends a second ``user=`` after a genuine payload and
    the signature still matches the fields that were signed.
    """
    genuine = make()
    smuggled = genuine + "&user=" + json.dumps({"id": STRANGER})
    with pytest.raises(InitDataError, match="duplicate_field"):
        check(smuggled)


def test_an_empty_or_malformed_string_is_refused() -> None:
    with pytest.raises(InitDataError, match="empty"):
        check("")
    with pytest.raises(InitDataError, match="malformed"):
        check("not-a-query-string")


def test_no_bot_token_refuses_rather_than_failing_the_comparison() -> None:
    """ "Wrong signature" would be a misleading answer to "not configured"."""
    with pytest.raises(InitDataError, match="no_bot_token"):
        check(make(), bot_token="")


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


def test_a_stale_payload_is_refused() -> None:
    """A valid signature is valid forever; freshness is the only expiry there is."""
    old = make(at=NOW - dt.timedelta(hours=25))
    with pytest.raises(InitDataError, match="expired"):
        check(old)


def test_a_payload_just_inside_the_window_is_accepted() -> None:
    assert check(make(at=NOW - dt.timedelta(seconds=290))) is not None


def test_a_payload_from_the_future_is_refused() -> None:
    with pytest.raises(InitDataError, match="from_the_future"):
        check(make(at=NOW + dt.timedelta(minutes=10)))


def test_small_clock_drift_is_tolerated() -> None:
    """A phone thirty seconds ahead of the server is normal, not an attack."""
    assert check(make(at=NOW + dt.timedelta(seconds=30))) is not None


def test_a_non_numeric_auth_date_is_refused() -> None:
    fields = {"auth_date": "yesterday", "user": json.dumps({"id": OWNER})}
    with pytest.raises(InitDataError, match="bad_auth_date"):
        check(sign(fields, bot_token=BOT_TOKEN))


# ---------------------------------------------------------------------------
# The owner check -- a valid signature is not an authorisation
# ---------------------------------------------------------------------------


def test_a_stranger_with_a_perfectly_valid_payload_is_refused() -> None:
    """Anyone who opens the bot gets a genuinely signed initData of their own."""
    with pytest.raises(InitDataError, match="not_the_owner"):
        check(make(user_id=STRANGER))


def test_no_configured_owner_means_nobody_is_the_owner() -> None:
    """Fail closed, like the bot's router filter. The alternative lets in whoever asks."""
    with pytest.raises(InitDataError, match="no_owner_configured"):
        check(make(), owner=None)


def test_a_payload_with_no_user_object_is_refused() -> None:
    fields = {"auth_date": str(int(NOW.timestamp()))}
    with pytest.raises(InitDataError, match="no_user"):
        check(sign(fields, bot_token=BOT_TOKEN))


def test_a_user_object_with_a_string_id_is_refused() -> None:
    """``"8830977880" != 8830977880`` in Python, and the check must not coerce."""
    fields = {
        "auth_date": str(int(NOW.timestamp())),
        "user": json.dumps({"id": str(OWNER)}),
    }
    with pytest.raises(InitDataError, match="no_user"):
        check(sign(fields, bot_token=BOT_TOKEN))


# ---------------------------------------------------------------------------
# The specification's own details
# ---------------------------------------------------------------------------


def test_the_signature_field_is_signed_like_every_other() -> None:
    """The production bug, and the test that used to assert it.

    This file previously said ``signature`` "rides alongside and is not signed",
    appended one to a finished payload, and required it to still verify. That is
    only true if ``signature`` is left out of the check string -- and leaving it
    out is what made every genuine payload from a Bot API 8.0 client fail as
    ``bad_signature``, which is exactly what a forgery looks like.

    ``signature`` does belong to a separate Ed25519 scheme. It is still a
    received field, and the bot-token HMAC covers every received field but
    ``hash``.
    """
    signed_with_it = make(signature="3G7ktYVQ_ExampleEd25519Signature")
    assert check(signed_with_it) is not None, "a payload carrying signature must verify"

    # And the old test's move -- bolting one on afterwards -- must now fail,
    # because it changes the signed material.
    with pytest.raises(InitDataError, match="bad_signature"):
        check(make() + "&signature=abc123")


def test_a_payload_signed_the_reference_way_is_accepted() -> None:
    """An oracle that cannot share our mistake.

    Both halves of this module were written here -- ``verify`` and the ``sign``
    helper it is tested with -- so when the rule about which fields are signed
    was wrong, the two agreed with each other and the suite stayed green against
    a verifier that rejected every real payload.

    So this one does not use ``sign`` at all. It builds the string the way
    Telegram's specification says and aiogram implements it (pop ``hash``, sort
    the rest, join with newlines), has aiogram confirm the construction is
    valid, and then requires *our* verifier to accept it. If we ever disagree
    with the reference about which fields are covered, this fails.
    """
    import hashlib
    import hmac as _hmac
    from urllib.parse import urlencode

    from aiogram.utils.web_app import check_webapp_signature

    fields = {
        "auth_date": str(int(NOW.timestamp())),
        "chat_type": "sender",
        "query_id": "AAF_test",
        # The field the bug was about. A client on Bot API 8.0 or later sends
        # one on every open, so this is the ordinary case and not an edge one.
        "signature": "3G7ktYVQ_ExampleEd25519Signature",
        "user": json.dumps(
            {"id": OWNER, "first_name": "Saeid", "username": "saeid", "language_code": "fa"},
            separators=(",", ":"),
        ),
    }

    # The specification, written out rather than imported, so this test states
    # the rule instead of inheriting it.
    check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = _hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    digest = _hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    payload = urlencode({**fields, "hash": digest})

    assert check_webapp_signature(BOT_TOKEN, payload), (
        "the reference implementation rejects this payload, so the test built it wrong"
    )
    assert verify(payload, bot_token=BOT_TOKEN, owner_telegram_id=OWNER, now=NOW), (
        "aiogram accepts this payload and we do not -- our check string is wrong"
    )
