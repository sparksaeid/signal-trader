"""``/accounts`` -- the venues, and the credentials the owner rotates themselves.

**Nothing here ever carries a secret outbound.** Not the key, not a masked
prefix of it, not the last four characters. The only thing that leaves is
``key_fingerprint`` -- a hash the system already stores so it can tell two
accounts apart -- and ``key_version``, which is a counter. An endpoint that
returned "sk-live-…8f2c" would be an endpoint that leaks four characters of a
credential into a screenshot, and four is enough to confirm a guess.

**Credentials are write-only for a reason beyond secrecy.** The owner is not
editing a stored value, they are *replacing* one: the old key keeps working
until the new one has been proved good against the venue. A form pre-filled
with the current key would suggest otherwise, and would be pre-filled with
something the server refuses to send anyway.

This is the screen that makes key rotation a thing the client does rather than
a thing they ask for. That was a scope decision from the start -- a rotation
that needs SSH is a rotation that gets postponed, which is how a leaked key
stays live.
"""

from __future__ import annotations

from src.api.schemas.base import Amount, ApiRequest, ApiResponse, Timestamp
from src.domain.enums import (
    Environment,
    ExchangeCode,
    HealthStatus,
    InstrumentKind,
    MarginMode,
    PositionMode,
    VenueKind,
)


class AccountOut(ApiResponse):
    """One exchange account. No secrets, by construction."""

    account_id: int
    label: str
    exchange: ExchangeCode
    environment: Environment
    venue_kind: VenueKind = VenueKind.CRYPTO_PERP
    instrument_kind: InstrumentKind | None = None
    is_enabled: bool
    priority: int

    position_mode: PositionMode
    margin_mode: MarginMode
    default_leverage: int

    health: HealthStatus
    health_error: str | None = None
    last_health_at: Timestamp | None = None
    consecutive_failures: int = 0

    #: A hash of the key, not the key. Enough to tell two accounts apart and to
    #: confirm a rotation actually changed something; useless to anyone else.
    key_fingerprint: str | None = None
    #: Bumped on every replacement. Part of the encryption AAD, so ciphertext
    #: written under an older version cannot be replayed under this one.
    key_version: int = 1
    has_credentials: bool = False

    #: The venue's most recent answer, as history rather than a live call. A
    #: list endpoint that fetched balances would fan out to the venue once per
    #: account and time out when the venue is slow -- on the screen the owner
    #: opens *because* something is wrong.
    balance_free: Amount | None = None
    balance_total: Amount | None = None
    #: Named as the venue names it. BingX's demo settles in **VST**, and code
    #: that assumed USDT would show a zero balance for a funded account.
    balance_asset: str | None = None
    balance_at: Timestamp | None = None
    #: The last day of total balance, oldest first, thinned to a sparkline's
    #: worth of points. From the stored samples, never a venue call.
    balance_trend: tuple[Amount, ...] = ()

    created_at: Timestamp


class CredentialRequest(ApiRequest):
    """A new key, on its way in. Never on its way out.

    ``passphrase`` is optional because it is per-venue: some want one, most do
    not, and ``GET /meta/venues`` says which -- so the form is built from the
    venue list rather than from a hardcoded guess.
    """

    api_key: str
    api_secret: str
    passphrase: str | None = None


class AccountCreate(ApiRequest):
    """Add a venue. Mirrors ``scripts/add_exchange_account.py``.

    MT5 is different by design: the user adds the account, then mints a token
    and installs the bridge. No trading password is sent to the platform, so the
    credential fields are optional and ignored for an MT5 account.
    """

    label: str
    exchange: ExchangeCode
    environment: Environment
    venue_kind: VenueKind = VenueKind.CRYPTO_PERP
    api_key: str | None = None
    api_secret: str | None = None
    passphrase: str | None = None
    #: Hosted MT5 only. The password is encrypted at rest and never returned.
    login: int | None = None
    password: str | None = None
    server: str | None = None
    default_leverage: int = 5
    position_mode: PositionMode | None = None
    margin_mode: MarginMode | None = None


class AccountUpdate(ApiRequest):
    """Ordinary settings. Deliberately cannot touch credentials.

    Separate from the credential endpoint for the reason
    ``scripts/account_settings.py`` gives: mixing the two would mean either
    typing a secret to change a leverage default, or a credential path that runs
    when no credential was given.
    """

    label: str | None = None
    is_enabled: bool | None = None
    priority: int | None = None
    default_leverage: int | None = None
    position_mode: PositionMode | None = None
    margin_mode: MarginMode | None = None


class CredentialVerdict(ApiResponse):
    """What the venue said when the new key was tried.

    Returned by both the test endpoint and the replacement, because they are the
    same question asked at different moments.
    """

    ok: bool
    #: The venue's own sentence when it refused. Shown verbatim: "Incorrect
    #: apiKey" and "IP not allowed" send an operator to completely different
    #: places, and paraphrasing them loses that.
    detail: str = ""
    #: Present when the check succeeded, so the owner can see the key reached
    #: the account they meant rather than a different one.
    balance_usd: str | None = None


__all__ = [
    "AccountCreate",
    "AccountOut",
    "AccountUpdate",
    "CredentialRequest",
    "CredentialVerdict",
]
