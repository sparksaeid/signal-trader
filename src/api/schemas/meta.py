"""The vocabulary the client renders, served rather than duplicated.

Every enum in this system already has its Persian and English sentence in Python
-- :mod:`src.domain.deny` for the refusals, :mod:`src.notifications.labels` for
everything else -- because the bot has needed them since phase 6. The Mini App
needs exactly the same words.

Copying those tables into TypeScript would give this project two catalogues for
one vocabulary, kept in sync by hand. That is the defect it has named in three
other places: two encoders for one value in the reference bot, two channel
scripts here, two spellings of a chat id in Telegram. So the client is given the
words instead, once, cached by ``ETag``, and holds no vocabulary of its own.

**Both languages travel together.** The payload is a few kilobytes and it means
switching language is a re-render rather than a round trip -- and a language
switch that has to wait for the network is a language switch that looks broken.
"""

from __future__ import annotations

from pydantic import Field

from src.api.schemas.base import ApiResponse, Timestamp
from src.domain.enums import VenueKind


class EnumValue(ApiResponse):
    """One member of an enum, with the words for it."""

    value: str
    fa: str
    en: str
    #: Only the notification kinds carry one. Present here rather than in a
    #: second endpoint because it is part of the same catalogue.
    icon: str | None = None
    #: Which half of its enum this member belongs to, when the enum has halves
    #: the client must render differently.
    #:
    #: Only ``reject_code`` uses it, and it carries a real decision: a rejection
    #: grouped ``bot`` means the message was never read, so it is not the
    #: owner's message that needs fixing and resending it will work once the
    #: cause is dealt with. Served rather than partitioned in TypeScript for the
    #: reason the whole catalogue exists -- the vocabulary, and which side of it
    #: a code falls on, lives in Python.
    group: str | None = None


class EnumCatalogue(ApiResponse):
    """Every enum the UI renders, keyed by a snake_case name.

    A mapping rather than thirty named fields: the client looks a name up at the
    point it needs it, and adding an enum on the server does not require a client
    release to see it.
    """

    generated_at: Timestamp
    enums: dict[str, tuple[EnumValue, ...]]


class VenueField(ApiResponse):
    """One credential input the account form should render."""

    name: str
    #: Always true today; declared so a future optional field does not need a
    #: client change.
    required: bool = True
    secret: bool = True


class Venue(ApiResponse):
    """A tradable venue, as the account form needs to see it."""

    code: str
    fa: str
    en: str
    #: Empty for the paper simulator, which has no credentials to ask for.
    credential_fields: tuple[VenueField, ...] = ()
    environments: tuple[str, ...] = ()
    #: One key serves every environment -- true of BingX, where the demo account
    #: is the same credential against a different hostname.
    shared_credential: bool = True


class VenueList(ApiResponse):
    venues: tuple[Venue, ...] = ()


class RiskTemplate(ApiResponse):
    """A starter posture for the gates -- a place to begin, not a mode.

    ``gates`` is a mapping rather than named fields for the same reason
    :class:`EnumCatalogue` is: the client applies whatever keys arrive to the
    form rows it already draws, so changing what a template sets is a server
    change alone. Every value is JSON-encoded the way ``PATCH /risk-profiles``
    expects to receive it -- decimals as strings, enums as their wire value --
    so the client can put them straight into the form without knowing what any
    of them mean.
    """

    code: str
    fa: str
    en: str
    #: One line saying who the posture is for, shown under the name.
    fa_note: str
    en_note: str
    #: ``crypto_perp`` or ``mt5``. The client shows only the postures for the
    #: venue of the account the gates route to; a broker has no use for a
    #: three-rung take-profit ladder and a perp has no lot size.
    venue: VenueKind
    gates: dict[str, object] = Field(default_factory=dict)


class RiskTemplateList(ApiResponse):
    templates: tuple[RiskTemplate, ...] = ()


__all__ = [
    "EnumCatalogue",
    "EnumValue",
    "RiskTemplate",
    "RiskTemplateList",
    "Venue",
    "VenueField",
    "VenueList",
]
