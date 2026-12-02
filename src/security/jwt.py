"""The session token, and the reasons it is as small as it is.

Fifteen minutes, HS256, four claims, and **no refresh token**. That last one is
the decision worth explaining, because omitting a refresh token usually means
worse ergonomics and here it means better.

A browser app needs a refresh token because once the user has signed in, the
original credential is gone -- there is nothing left to re-authenticate with, so
a long-lived second credential has to be kept somewhere. A Mini App is not in
that position. ``Telegram.WebApp.initData`` is still there, in memory, for as
long as the webview is open. So on a 401 the client simply signs in again, from
the credential it already holds, and replays the request. The user sees nothing.

Adding a refresh token would therefore introduce a second long-lived credential
into a webview -- the exact thing worth avoiding -- in exchange for a round trip
every fifteen minutes that nobody can perceive.

**The access token is never persisted either.** It lives in memory in the client
and dies with the webview. ``localStorage`` survives the session, and a token in
storage is a token in every backup, sync and devtools panel that touches it.
"""

from __future__ import annotations

import datetime as dt
import uuid
from dataclasses import dataclass

import jwt

#: Symmetric, because there is exactly one issuer and one verifier and they are
#: the same process. An asymmetric algorithm would buy key distribution that
#: nothing here needs.
ALGORITHM = "HS256"

#: What a token is for. Checked on verify, so a token minted for one purpose
#: cannot be replayed as another if this file ever grows a second kind.
AUDIENCE = "sst-miniapp"
ISSUER = "sst"


class TokenError(Exception):
    """A token that cannot be trusted, and a stable reason for the log."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True, slots=True)
class Claims:
    """A verified token's contents.

    ``owner_id`` is this system's own id, not Telegram's. The Telegram id
    authenticated the person; every query downstream is scoped by the owner row,
    and putting the database id in the token is what stops each request from
    re-resolving it. ``role`` is a hint for the client; the server re-reads the
    role from the database on every request.
    """

    owner_id: int
    telegram_user_id: int
    issued_at: dt.datetime
    expires_at: dt.datetime
    token_id: str
    role: str = "user"


def mint(
    *,
    owner_id: int,
    telegram_user_id: int,
    secret: str,
    ttl_seconds: int,
    role: str = "user",
    now: dt.datetime | None = None,
) -> tuple[str, Claims]:
    """Issue a token, and hand back the claims that went into it.

    Returning both means the caller can tell the client when this expires
    without decoding what it just encoded.
    """
    if not secret:
        raise TokenError("no_secret")

    issued = now or dt.datetime.now(dt.UTC)
    expires = issued + dt.timedelta(seconds=ttl_seconds)
    claims = Claims(
        owner_id=owner_id,
        telegram_user_id=telegram_user_id,
        issued_at=issued,
        expires_at=expires,
        token_id=uuid.uuid4().hex,
        role=role,
    )
    token = jwt.encode(
        {
            "sub": str(owner_id),
            "tg": telegram_user_id,
            "role": role,
            "iat": int(issued.timestamp()),
            "exp": int(expires.timestamp()),
            "jti": claims.token_id,
            "aud": AUDIENCE,
            "iss": ISSUER,
        },
        secret,
        algorithm=ALGORITHM,
    )
    return token, claims


def verify(token: str, *, secret: str) -> Claims:
    """Decode and validate, or raise :class:`TokenError`.

    ``algorithms`` is a fixed list rather than whatever the token asks for. A
    verifier that trusts the header's ``alg`` accepts ``none`` and accepts a
    token signed with the public half of an asymmetric pair -- the two oldest
    JWT vulnerabilities, both of which are configuration rather than code.

    **No injectable clock, deliberately.** PyJWT validates ``exp`` against the
    real time and offers no seam for a fake one. An accepted-and-ignored ``now``
    parameter would read as testable and be a lie -- the same defect as a
    documented environment variable nothing reads. Tests control the clock where
    it actually exists, in :func:`mint`.
    """
    if not secret:
        raise TokenError("no_secret")
    if not token:
        raise TokenError("empty")

    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "jti", "aud", "iss"]},
            leeway=dt.timedelta(seconds=10),
        )
    except jwt.ExpiredSignatureError as exc:
        # Distinguished from every other failure because the client's response is
        # different: expiry means re-authenticate silently, anything else means
        # something is wrong.
        raise TokenError("expired") from exc
    except jwt.InvalidTokenError as exc:
        raise TokenError("invalid") from exc

    try:
        owner_id = int(payload["sub"])
        telegram_user_id = int(payload["tg"])
    except (KeyError, TypeError, ValueError) as exc:
        raise TokenError("malformed_claims") from exc

    return Claims(
        owner_id=owner_id,
        telegram_user_id=telegram_user_id,
        issued_at=dt.datetime.fromtimestamp(payload["iat"], tz=dt.UTC),
        expires_at=dt.datetime.fromtimestamp(payload["exp"], tz=dt.UTC),
        token_id=str(payload["jti"]),
        role=str(payload.get("role", "user")),
    )


__all__ = ["ALGORITHM", "AUDIENCE", "ISSUER", "Claims", "TokenError", "mint", "verify"]
