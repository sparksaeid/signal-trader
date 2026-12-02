"""One way to name a Telegram chat, everywhere.

Telegram has two spellings for the same channel and they differ by a prefix.
``Dialog.entity.id`` -- what ``scripts/list_dialogs.py`` records and what
``channel.tg_chat_id`` therefore holds -- is the bare id, ``2221745662``. The
same channel arrives on an event as ``event.chat_id``, which is
``-1002221745662``: the ``-100`` marks it as a channel rather than a user or a
small group.

Left unreconciled this is a silent, total failure. The watched set is built from
the database and compared against the event id, the two never match, every
message is ignored, and nothing anywhere reports an error -- the bot simply
appears to be running and never sees a signal. It is exactly the kind of bug
that is invisible until someone asks why no trades happened all week.

So both spellings are folded to the bare id before anything compares them.
"""

from __future__ import annotations

#: Telegram's marker for a channel or supergroup in the ``-100…`` form.
CHANNEL_PREFIX = -100_0000000000


def bare_chat_id(value: int) -> int:
    """The id without Telegram's peer-type prefix.

    ``-1002221745662`` and ``2221745662`` both return ``2221745662``. A negative
    id that is *not* in channel form -- a legacy small group, ``-12345`` -- keeps
    its magnitude, because that is its actual identity.
    """
    if value >= 0:
        return value
    text = str(-value)
    if text.startswith("100") and len(text) > 3:
        return int(text[3:])
    return -value


def channel_form(bare: int) -> int:
    """The ``-100…`` form, for handing an id back to Telethon."""
    return CHANNEL_PREFIX - abs(bare) if bare >= 0 else bare


__all__ = ["CHANNEL_PREFIX", "bare_chat_id", "channel_form"]
