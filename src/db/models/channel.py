"""Signal channels and how they route to accounts."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Ratio, enum_column
from src.domain.enums import ChannelKind, ChannelMode, Language


class Channel(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """A Telegram chat we read signals from.

    Identified by ``tg_chat_id`` rather than by username: a private channel may
    have no username at all, and a public one can be renamed. The reference
    projects keyed on the username string and then stripped emoji off it in the
    data layer to undo the UI's own formatting.
    """

    __tablename__ = "channel"
    __table_args__ = (
        UniqueConstraint("owner_id", "tg_chat_id", name="uq_channel_owner_id_tg_chat_id"),
    )

    tg_chat_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    #: Needed by Telethon to resolve a private entity the client has not cached.
    access_hash: Mapped[int | None] = mapped_column(BigInteger)

    username: Mapped[str | None] = mapped_column(String(128))
    title: Mapped[str | None] = mapped_column(String(256))
    kind: Mapped[ChannelKind] = mapped_column(
        enum_column(ChannelKind, name="channel_kind"),
        nullable=False,
        default=ChannelKind.CHANNEL,
        server_default=ChannelKind.CHANNEL.value,
    )
    is_private: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    language: Mapped[Language] = mapped_column(
        enum_column(Language, name="channel_language"),
        nullable=False,
        default=Language.EN,
        server_default=Language.EN.value,
    )

    #: Per-channel parser configuration: which regex pack to try first, symbol
    #: aliases this channel uses, few-shot examples for the LLM fallback.
    parser_hints: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    #: Channel-level default; a routing row may still override it per account.
    risk_profile_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("risk_profile.id", ondelete="SET NULL")
    )
    #: Whether a signal similar to one already holding this symbol's slot opens
    #: a second position. ``NULL`` inherits the owner default, like the routing
    #: columns below; only the routing resolver may read the NULL.
    allow_parallel_same_symbol: Mapped[bool | None] = mapped_column(Boolean)

    # ---------------------------------------------------------------- routing
    #
    # Every column below is nullable, and ``NULL`` means *inherit from
    # owner_defaults* rather than "unset". Nothing outside
    # :mod:`src.trading.routing` may read them directly: a resolved route is the
    # only shape the rest of the system is allowed to see, because a raw NULL
    # here is not a value and treating it as one is how ``None / 100`` reaches
    # the trade path.

    #: Demo account or live account. ``NULL`` inherits the owner's default for
    #: newly-added channels.
    mode: Mapped[ChannelMode | None] = mapped_column(enum_column(ChannelMode, name="channel_mode"))

    #: Send *this* channel somewhere other than the owner's default account for
    #: the mode. Two columns rather than one, because a channel can be moved to
    #: a different live account without disturbing where its demo trades go --
    #: and switching modes must not silently change which account is meant.
    monitoring_account_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="SET NULL")
    )
    trading_account_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="SET NULL")
    )

    #: Rolling counters for the UI (messages seen, parse hit rate, win rate).
    #: Denormalised on purpose: recomputing them per render is a table scan.
    stats: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )


class ChannelAccountRouting(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """Which accounts act on which channel, and how.

    This table is the fan-out: one signal produces one trade per enabled routing
    row. Keeping it explicit -- rather than "every account trades every channel"
    -- is what lets the owner run one channel live on a small account while it is
    still on probation, and everything else on paper.
    """

    __tablename__ = "channel_account_routing"
    __table_args__ = (
        UniqueConstraint(
            "channel_id",
            "exchange_account_id",
            name="uq_channel_account_routing_channel_id_exchange_account_id",
        ),
        CheckConstraint("size_multiplier > 0", name="size_multiplier_positive"),
        Index(
            "ix_channel_account_routing_enabled",
            "owner_id",
            "channel_id",
            postgresql_where=text("is_enabled"),
        ),
    )

    channel_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("channel.id", ondelete="CASCADE"), nullable=False
    )
    exchange_account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="CASCADE"), nullable=False
    )

    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    #: Most specific level of the profile resolution chain.
    risk_profile_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("risk_profile.id", ondelete="SET NULL")
    )

    #: Scales the resolved risk for this pairing only -- "trade this channel at
    #: half size on this account" without cloning a whole profile.
    size_multiplier: Mapped[Decimal] = mapped_column(
        Ratio, nullable=False, default=Decimal("1"), server_default=text("1")
    )
    #: Deliberately trade the opposite of what the channel says. Sounds like a
    #: joke; is a real strategy for a channel with a proven negative edge.
    invert_side: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
