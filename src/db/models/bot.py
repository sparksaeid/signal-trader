"""Where a Telegram conversation is, mid-dialog.

aiogram's default finite-state-machine storage is a dictionary in memory, and
the plan rejected it before a line of the bot existed. The reason is small and
concrete: a multi-step dialog -- "which account?", "how much?", "confirm" --
survives a deploy, a crash and a restart if it lives in Postgres, and does not
if it lives in a dict. The owner's half-finished answer is not worth losing, and
worse, a dialog that silently forgets its state answers the *next* question as
though it were the previous one.

Not owner-scoped, and that is deliberate rather than an oversight. The key
arrives from Telegram before anything has resolved which owner is speaking, so
scoping it would mean a query to write a row whose whole purpose is to be
cheap. The bot answers exactly one Telegram user id -- everything else is
dropped by the owner filter before a handler runs -- so the scoping this table
would express is already enforced one layer up.
"""

from __future__ import annotations

from sqlalchemy import BigInteger, Index, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, TimestampMixin


class BotDialogState(Base, TimestampMixin):
    """One conversation's state and its accumulated answers."""

    __tablename__ = "bot_dialog_state"
    __table_args__ = (Index("ix_bot_dialog_state_chat_id_user_id", "chat_id", "user_id"),)

    #: The whole of aiogram's ``StorageKey``, flattened. A single text primary
    #: key rather than a composite of the parts, because two of those parts are
    #: nullable -- and a NULL in a composite primary key is not a value that can
    #: be matched, so the same conversation would insert a second row every
    #: time. Built by one documented function, so the flattening is reversible
    #: by reading it.
    key: Mapped[str] = mapped_column(String(200), primary_key=True)

    #: Denormalised out of the key, for the only question anyone will ask of
    #: this table by hand: "what was this chat in the middle of?"
    bot_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    #: The state name, or NULL for "in a conversation, but not in a dialog".
    state: Mapped[str | None] = mapped_column(String(128))

    #: What has been answered so far.
    data: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )


__all__ = ["BotDialogState"]
