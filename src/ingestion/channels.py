"""Adding a channel the owner wants watched.

Three routes in, one identity out:

* **tap it from the dialog list** -- the primary route, and the only one with no
  way to get it wrong. The account's own dialogs are already known, private
  channels appear because the userbot is a member of them, and the owner picks
  rather than types.
* **paste** an ``@username``, a ``t.me`` link, or a numeric id.
* **forward** a message from the channel, which carries the peer outright.

All three resolve through Telethon against the owner's own session, and all
three store the **peer id** as the key.

**Never the username.** The reference keys its watch list on username
(``refresh_watched_from_db`` reads ``get_all_channel_usernames()``) and pays for
it twice over: a channel that renames stops resolving and never recovers, and a
channel with no username at all -- which is what a private channel is, and what
most paid signal channels are -- cannot be added by any route. Username is
stored, because it is what the owner recognises, but it is a label rather than
an identity and it is refreshed from Telegram on every resolve.

**We do not join.** Joining is a side effect on a real person's account, it is
rate-limited, and repeated joins get accounts flagged. The userbot has to be a
member already, and when it is not, the message says exactly that rather than
failing with something about entities.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Protocol

from src.config.logging import get_logger
from src.db.models.channel import Channel
from src.domain.enums import ChannelKind
from src.ingestion.identity import bare_chat_id

log = get_logger(__name__)

#: ``https://t.me/foo``, ``t.me/foo``, ``@foo``, ``foo``. Private invite links
#: (``t.me/+abc`` and the older ``t.me/joinchat/abc``) are matched so they can be
#: *rejected clearly*: following one would be joining.
_LINK = re.compile(r"^(?:https?://)?(?:t\.me|telegram\.me)/(?P<rest>.+)$", re.IGNORECASE)
_INVITE = re.compile(r"^\+|^joinchat/", re.IGNORECASE)
_USERNAME = re.compile(r"^@?(?P<name>[A-Za-z][A-Za-z0-9_]{3,31})$")


class EntityResolver(Protocol):
    """The one thing this module needs from Telethon.

    A Protocol so the whole flow can be tested without a network, a session, or
    a real account -- and so the resolver can be swapped for the Mini App's
    dialog cache later without touching any of the logic here.
    """

    async def get_entity(self, target: str | int) -> Any: ...


@dataclass(frozen=True, slots=True)
class ResolvedChannel:
    """What Telegram says this channel is, right now."""

    tg_chat_id: int
    title: str
    username: str | None
    kind: ChannelKind
    access_hash: int | None
    participants: int | None

    @property
    def is_private(self) -> bool:
        return self.username is None


class AddChannelError(Exception):
    """Why a channel could not be added, in words the owner can act on.

    A plain exception rather than a frozen dataclass, and that is not a style
    choice: Python assigns ``__traceback__`` on the exception object as it
    propagates, and a ``frozen=True`` dataclass refuses the assignment. The
    failure surfaces far from the cause -- ``TypeError: super(type, obj)`` raised
    inside ``contextlib`` while unwinding -- so the original error is lost and
    replaced by one about the error machinery.
    """

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def parse_target(raw: str) -> str | int:
    """Turn whatever the owner pasted into something Telethon accepts.

    Raises :class:`AddChannelError` for an invite link rather than following it,
    because following one is joining, and joining is a side effect on someone's
    real account that this system does not take on their behalf.
    """
    text = (raw or "").strip()
    if not text:
        raise AddChannelError("empty", "nothing to look up")

    link = _LINK.match(text)
    if link:
        rest = link.group("rest").strip("/")
        if _INVITE.match(rest):
            raise AddChannelError(
                "invite_link",
                "this is an invite link. Join the channel with the account first, "
                "then add it here -- the bot does not join on your behalf.",
            )
        text = rest.split("/", 1)[0]

    if _INVITE.match(text):
        raise AddChannelError(
            "invite_link",
            "this is an invite link. Join the channel with the account first, "
            "then add it here -- the bot does not join on your behalf.",
        )

    stripped = text.lstrip("@")
    if stripped.lstrip("-").isdigit():
        # Telethon wants the -100 form for a channel; our storage wants the bare
        # one. Convert on the way in, and again on the way out.
        return int(text.lstrip("@"))

    match = _USERNAME.match(text)
    if not match:
        raise AddChannelError(
            "unrecognised",
            f"{text!r} is not a username, a t.me link, or a numeric id",
        )
    return "@" + match.group("name")


def _kind_of(entity: Any) -> ChannelKind:
    if getattr(entity, "broadcast", False):
        return ChannelKind.CHANNEL
    if getattr(entity, "megagroup", False) or getattr(entity, "title", None):
        return ChannelKind.SUPERGROUP
    return ChannelKind.USER


async def resolve(resolver: EntityResolver, raw: str) -> ResolvedChannel:
    """Ask Telegram what this is, using the owner's own session.

    A failure here is almost always one thing -- the account is not a member --
    so that is what the message says. The reference's wording is the right one
    and worth keeping: *"make sure your account has access to the channel"*.
    """
    target = parse_target(raw)
    try:
        entity = await resolver.get_entity(target)
    except Exception as exc:
        log.info("channel.resolve_failed", target=str(target), error=type(exc).__name__)
        raise AddChannelError(
            "not_accessible",
            "could not find that channel with this account. If it is private, "
            "make sure the account is a member of it first.",
        ) from exc

    return from_entity(entity)


def from_entity(entity: Any) -> ResolvedChannel:
    """One Telethon entity, read into this module's own shape.

    Extracted from :func:`resolve` when the Mini App's dialog picker needed the
    same reading. The dialog list arrives as entities already -- it never calls
    ``get_entity`` -- and a second transcription of these six fields is how the
    picker and the adder would come to disagree about what a channel is called.
    """
    raw_id = getattr(entity, "id", None)
    if raw_id is None:
        raise AddChannelError("not_a_channel", "that resolved to something without an id")

    return ResolvedChannel(
        tg_chat_id=bare_chat_id(int(raw_id)),
        title=str(getattr(entity, "title", "") or ""),
        username=getattr(entity, "username", None),
        kind=_kind_of(entity),
        access_hash=getattr(entity, "access_hash", None),
        participants=getattr(entity, "participants_count", None),
    )


def apply_to(channel: Channel, found: ResolvedChannel) -> Channel:
    """Write the volatile fields onto a row, keeping the id as the anchor.

    Called on every add, including re-adds. A channel that renamed itself since
    it was added gets its new title and username here -- which is exactly the
    repair the reference cannot perform, because it wrote
    ``ON DUPLICATE KEY UPDATE username = username``, a deliberate no-op.
    """
    channel.title = found.title or channel.title
    channel.username = found.username
    channel.kind = found.kind
    channel.is_private = found.is_private
    if found.access_hash is not None:
        channel.access_hash = found.access_hash
    return channel


__all__ = [
    "AddChannelError",
    "EntityResolver",
    "ResolvedChannel",
    "apply_to",
    "from_entity",
    "parse_target",
    "resolve",
]
