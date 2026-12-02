"""The session token, and the limiter on the door it comes through."""

from __future__ import annotations

import datetime as dt

import jwt as pyjwt
import pytest

from src.api.ratelimit import RateLimiter
from src.security import jwt as tokens

pytestmark = pytest.mark.unit

SECRET = "a-test-signing-secret-long-enough-to-be-realistic"
NOW = dt.datetime(2026, 8, 29, 12, 0, tzinfo=dt.UTC)


def a_token(**over: object) -> str:
    """A token against the *real* clock unless a test moves it deliberately.

    ``verify`` has no injectable clock -- PyJWT checks ``exp`` against real time
    -- so the happy path has to be minted in the present or it fails for a reason
    the test was not written to observe.
    """
    token, _ = tokens.mint(
        owner_id=int(over.pop("owner_id", 1)),  # type: ignore[arg-type]
        telegram_user_id=int(over.pop("telegram_user_id", 8830977880)),  # type: ignore[arg-type]
        secret=str(over.pop("secret", SECRET)),
        ttl_seconds=int(over.pop("ttl_seconds", 900)),  # type: ignore[arg-type]
        now=over.pop("now", None),  # type: ignore[arg-type]
    )
    return token


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


# ---------------------------------------------------------------------------
# Minting and verifying
# ---------------------------------------------------------------------------


def test_a_minted_token_verifies_and_carries_both_ids() -> None:
    claims = tokens.verify(a_token(), secret=SECRET)
    assert claims.owner_id == 1
    assert claims.telegram_user_id == 8830977880


def test_the_claims_come_back_without_decoding_what_was_just_encoded() -> None:
    """The client is told when this expires so it can refresh before a 401."""
    _, claims = tokens.mint(owner_id=1, telegram_user_id=2, secret=SECRET, ttl_seconds=900, now=NOW)
    assert claims.expires_at == NOW + dt.timedelta(seconds=900)
    assert claims.issued_at == NOW


def test_each_token_has_its_own_id() -> None:
    """So one can be traced through the log without matching on the whole string."""
    first = tokens.verify(a_token(), secret=SECRET)
    second = tokens.verify(a_token(), secret=SECRET)
    assert first.token_id != second.token_id


# ---------------------------------------------------------------------------
# Refusal
# ---------------------------------------------------------------------------


def test_a_token_signed_with_another_secret_is_refused() -> None:
    with pytest.raises(tokens.TokenError, match="invalid"):
        tokens.verify(a_token(secret="a-different-secret-entirely"), secret=SECRET)


def test_expiry_has_its_own_reason_because_the_client_reacts_differently() -> None:
    """Expired means re-authenticate silently; invalid means something is wrong."""
    stale = a_token(ttl_seconds=60, now=_now() - dt.timedelta(hours=2))
    with pytest.raises(tokens.TokenError) as caught:
        tokens.verify(stale, secret=SECRET)
    assert caught.value.reason == "expired"


def test_the_none_algorithm_is_refused() -> None:
    """The oldest JWT vulnerability, and it is configuration rather than code."""
    forged = pyjwt.encode(
        {
            "sub": "1",
            "tg": 8830977880,
            "iat": int(_now().timestamp()),
            "exp": int((_now() + dt.timedelta(hours=1)).timestamp()),
            "jti": "forged",
            "aud": tokens.AUDIENCE,
            "iss": tokens.ISSUER,
        },
        key="",
        algorithm="none",
    )
    with pytest.raises(tokens.TokenError, match="invalid"):
        tokens.verify(forged, secret=SECRET)


def test_a_token_for_another_audience_is_refused() -> None:
    """Nothing else mints tokens today; this is what keeps that true tomorrow."""
    other = pyjwt.encode(
        {
            "sub": "1",
            "tg": 1,
            "iat": int(_now().timestamp()),
            "exp": int((_now() + dt.timedelta(hours=1)).timestamp()),
            "jti": "x",
            "aud": "some-other-service",
            "iss": tokens.ISSUER,
        },
        SECRET,
        algorithm=tokens.ALGORITHM,
    )
    with pytest.raises(tokens.TokenError, match="invalid"):
        tokens.verify(other, secret=SECRET)


def test_a_token_missing_a_required_claim_is_refused() -> None:
    thin = pyjwt.encode(
        {"sub": "1", "exp": int((_now() + dt.timedelta(hours=1)).timestamp())},
        SECRET,
        algorithm=tokens.ALGORITHM,
    )
    with pytest.raises(tokens.TokenError, match="invalid"):
        tokens.verify(thin, secret=SECRET)


@pytest.mark.parametrize("value", ["", "not.a.token", "a.b.c"])
def test_nonsense_is_refused(value: str) -> None:
    with pytest.raises(tokens.TokenError):
        tokens.verify(value, secret=SECRET)


def test_no_secret_refuses_rather_than_verifying_anything() -> None:
    with pytest.raises(tokens.TokenError, match="no_secret"):
        tokens.verify(a_token(), secret="")
    with pytest.raises(tokens.TokenError, match="no_secret"):
        tokens.mint(owner_id=1, telegram_user_id=1, secret="", ttl_seconds=900)


# ---------------------------------------------------------------------------
# The limiter
# ---------------------------------------------------------------------------


def test_it_allows_up_to_the_limit_then_says_how_long_to_wait() -> None:
    limiter = RateLimiter(limit=3, window_seconds=60.0)
    assert all(limiter.check("caller", now=1.0 + i) is None for i in range(3))

    wait = limiter.check("caller", now=4.0)
    assert wait is not None and 0 < wait <= 60


def test_the_window_slides_rather_than_resetting_on_a_boundary() -> None:
    limiter = RateLimiter(limit=2, window_seconds=10.0)
    limiter.check("caller", now=0.0)
    limiter.check("caller", now=5.0)
    assert limiter.check("caller", now=9.0) is not None
    # The first attempt has aged out; one slot is free again.
    assert limiter.check("caller", now=11.0) is None


def test_callers_are_counted_separately() -> None:
    limiter = RateLimiter(limit=1, window_seconds=60.0)
    assert limiter.check("a", now=0.0) is None
    assert limiter.check("b", now=0.0) is None
    assert limiter.check("a", now=0.0) is not None


def test_a_success_clears_the_history() -> None:
    """A dropped connection mid-handshake must not lock the owner out."""
    limiter = RateLimiter(limit=2, window_seconds=60.0)
    limiter.check("caller", now=0.0)
    limiter.check("caller", now=1.0)
    limiter.forget("caller")
    assert limiter.check("caller", now=2.0) is None


def test_quiet_callers_are_pruned_rather_than_remembered_forever() -> None:
    limiter = RateLimiter(limit=1, window_seconds=10.0)
    limiter.check("gone", now=0.0)
    limiter.prune(now=100.0)
    # Observable rather than introspected: if the key were still there with its
    # old hit, the limit of one would refuse this.
    assert limiter.check("gone", now=100.0) is None


def test_reset_forgets_everyone() -> None:
    limiter = RateLimiter(limit=1, window_seconds=60.0)
    limiter.check("a", now=0.0)
    limiter.check("b", now=0.0)
    limiter.reset()
    assert limiter.check("a", now=0.0) is None
    assert limiter.check("b", now=0.0) is None
