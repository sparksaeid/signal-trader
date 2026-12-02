"""Sign-in, and what the client is told about who it is."""

from __future__ import annotations

from src.api.schemas.base import ApiRequest, ApiResponse, Timestamp


class SignIn(ApiRequest):
    """The only thing the client ever sends to authenticate."""

    #: The raw ``Telegram.WebApp.initData`` query string, unparsed. Parsing it on
    #: the client and sending fields would destroy the signature, which is
    #: computed over the exact bytes.
    init_data: str


class EntitlementsOut(ApiResponse):
    """What this user may do now, rendered without a second request."""

    status: str | None = None
    period_end: Timestamp | None = None
    max_accounts: int = 0
    max_channels: int = 0
    can_trade: bool = False
    can_read: bool = True
    days_remaining: int = 0


class OwnerProfile(ApiResponse):
    """Who is signed in, and the preferences every screen needs.

    ``language`` and ``timezone`` come from the owner row rather than from the
    device: the same person reading Persian on a phone set to English should get
    Persian, and a report's "today" is the owner's day, not the browser's.
    """

    id: int
    telegram_user_id: int
    first_name: str | None = None
    username: str | None = None
    language: str = "fa"
    timezone: str = "Asia/Tehran"
    photo_url: str | None = None
    role: str = "user"
    status: str = "active"


class Session(ApiResponse):
    """A minted session.

    ``expires_at`` is included so the client can refresh *before* a request
    fails, rather than discovering expiry as a 401 in the middle of an action.
    The 401 path still exists and is still silent -- this just means it is rarely
    taken.
    """

    token: str
    expires_at: Timestamp
    owner: OwnerProfile
    entitlements: EntitlementsOut | None = None


class MeOut(ApiResponse):
    """The current identity, without minting a second token."""

    owner: OwnerProfile
    entitlements: EntitlementsOut


Session.model_rebuild()
MeOut.model_rebuild()

__all__ = ["EntitlementsOut", "MeOut", "OwnerProfile", "Session", "SignIn"]
