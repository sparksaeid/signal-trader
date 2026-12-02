"""Raw inbound Telegram messages -- the idempotency anchor of the whole pipeline.

Every signal traces back to exactly one row here, and the unique constraint on
``(tg_chat_id, tg_message_id, edit_revision)`` is what makes a reposted,
forwarded or re-delivered message a no-op instead of a second live trade. In the
reference projects nothing tracked message identity at all, so a channel
reposting its own signal opened the position twice.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    BigInteger,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin
from src.db.types import Timestamp, enum_column
from src.domain.enums import RawMessageStatus


class RawMessage(Base, IdMixin, OwnerScopedMixin):
    __tablename__ = "raw_message"
    __table_args__ = (
        # The one constraint that makes duplicate execution impossible.
        UniqueConstraint(
            "tg_chat_id",
            "tg_message_id",
            "edit_revision",
            name="uq_raw_message_tg_chat_id_tg_message_id_edit_revision",
        ),
        Index("ix_raw_message_owner_id_received_at", "owner_id", "received_at"),
        # Near-duplicate detection: the same text reposted under a new message id
        # is still the same signal, and this index makes that lookup cheap.
        Index(
            "ix_raw_message_channel_id_text_sha256_received_at",
            "channel_id",
            "text_sha256",
            "received_at",
        ),
        Index(
            "ix_raw_message_status_pending",
            "status",
            postgresql_where=text("status IN ('received', 'parsing')"),
        ),
    )

    channel_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("channel.id", ondelete="CASCADE"), nullable=False
    )
    #: Duplicated from the channel so the uniqueness check needs no join, and so
    #: a message from a channel that is later deleted is still identifiable.
    tg_chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    tg_message_id: Mapped[int] = mapped_column(BigInteger, nullable=False)

    #: Telegram edits in place; we do not. Each edit is a new row, so the parse
    #: history of a signal that was corrected stays visible.
    edit_revision: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    #: Albums arrive as several messages sharing this id; the caption lives on one.
    grouped_id: Mapped[int | None] = mapped_column(BigInteger)
    reply_to_message_id: Mapped[int | None] = mapped_column(BigInteger)

    text_body: Mapped[str | None] = mapped_column(Text)
    #: SHA-256 of the normalised text, for the repost lookup above.
    text_sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    has_media: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    is_forward: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    forward_from: Mapped[str | None] = mapped_column(String(256))

    #: When the channel posted it, not when we saw it. Staleness is measured
    #: against this: a signal that took two minutes to reach us is two minutes old.
    posted_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    received_at: Mapped[dt.datetime] = mapped_column(
        Timestamp, nullable=False, server_default=text("now()")
    )

    status: Mapped[RawMessageStatus] = mapped_column(
        enum_column(RawMessageStatus, name="raw_message_status"),
        nullable=False,
        default=RawMessageStatus.RECEIVED,
        server_default=RawMessageStatus.RECEIVED.value,
    )
    #: Minted here and carried through parse, gate, trade, order and notification,
    #: so one grep reconstructs the entire life of a signal.
    correlation_id: Mapped[str] = mapped_column(
        UUID(as_uuid=False), nullable=False, server_default=text("gen_random_uuid()")
    )
