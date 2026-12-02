"""The MetaTrader 5 bridge worker: links, outbound commands and inbound events.

A link is one MT5 account. The token is never stored, only its SHA-256. A command
is written before the bridge can see it, carries a UUID idempotency key, and moves
through an explicit lifecycle. An event is an observation, not an order.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Timestamp, enum_column
from src.domain.enums import (
    Mt5CommandKind,
    Mt5CommandStatus,
    Mt5ConnectorMode,
    Mt5EventKind,
    Mt5LinkStatus,
)


class Mt5Link(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """The credential and health of one bridge installation."""

    __tablename__ = "mt5_link"
    __table_args__ = (
        UniqueConstraint(
            "exchange_account_id", name="uq_mt5_link_exchange_account_id"
        ),
        CheckConstraint("key_version >= 1", name="key_version_min"),
        Index("ix_mt5_link_status", "status"),
    )

    exchange_account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="CASCADE"), nullable=False
    )
    mode: Mapped[Mt5ConnectorMode] = mapped_column(
        enum_column(Mt5ConnectorMode, name="mt5_connector_mode"),
        nullable=False,
        default=Mt5ConnectorMode.HOSTED,
        server_default=Mt5ConnectorMode.HOSTED.value,
    )
    #: Hosted accounts only: the trading password, encrypted with the link AAD.
    password_ct: Mapped[bytes | None] = mapped_column(LargeBinary)
    key_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    status: Mapped[Mt5LinkStatus] = mapped_column(
        enum_column(Mt5LinkStatus, name="mt5_link_status"),
        nullable=False,
        default=Mt5LinkStatus.PENDING,
        server_default=Mt5LinkStatus.PENDING.value,
    )

    terminal_build: Mapped[int | None] = mapped_column(Integer)
    broker_company: Mapped[str | None] = mapped_column(String(200))
    login: Mapped[int | None] = mapped_column(BigInteger)
    server: Mapped[str | None] = mapped_column(String(200))
    currency: Mapped[str | None] = mapped_column(String(12))
    hedging: Mapped[bool | None] = mapped_column(Boolean)
    symbols_snapshot: Mapped[list | None] = mapped_column(JSONB)
    account_snapshot: Mapped[dict | None] = mapped_column(JSONB)
    #: The bridge-local Wine prefix. Never returned to a user.
    wine_prefix: Mapped[str | None] = mapped_column(String(256))

    last_seen_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    last_error: Mapped[str | None] = mapped_column(Text)
    revoked_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    #: Monotonic per link; the bridge refuses a command older than what it executed.
    next_seq: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=1, server_default=text("1")
    )

    @property
    def is_online(self) -> bool:
        return self.status is Mt5LinkStatus.CONNECTED

    @property
    def is_usable(self) -> bool:
        return self.status in (Mt5LinkStatus.CONNECTED, Mt5LinkStatus.DEGRADED)


class Mt5Command(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """One instruction waiting for, or answered by, the bridge.

    ``command_uid`` is the idempotency key. ``seq`` is the ordering guard. The bridge
    may repeat a poll; it must not execute a command twice, and the core must not
    resend an unknown command.
    """

    __tablename__ = "mt5_command"
    __table_args__ = (
        UniqueConstraint("link_id", "seq", name="uq_mt5_command_link_id_seq"),
        UniqueConstraint("command_uid", name="uq_mt5_command_command_uid"),
        Index("ix_mt5_command_poll", "link_id", "status", "created_at"),
        Index("ix_mt5_command_owner_trade", "owner_id", "trade_id"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
    )

    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("mt5_link.id", ondelete="CASCADE"), nullable=False
    )
    command_uid: Mapped[str] = mapped_column(
        UUID(as_uuid=False), nullable=False
    )
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    kind: Mapped[Mt5CommandKind] = mapped_column(
        enum_column(Mt5CommandKind, name="mt5_command_kind"), nullable=False
    )
    payload: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    status: Mapped[Mt5CommandStatus] = mapped_column(
        enum_column(Mt5CommandStatus, name="mt5_command_status"),
        nullable=False,
        default=Mt5CommandStatus.PENDING,
        server_default=Mt5CommandStatus.PENDING.value,
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    result: Mapped[dict | None] = mapped_column(JSONB)
    trade_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("trade.id", ondelete="SET NULL")
    )
    order_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("exchange_order.id", ondelete="SET NULL")
    )
    sent_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    completed_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    expires_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)


class Mt5Event(Base, IdMixin, OwnerScopedMixin):
    """An inbound heartbeat, position or deal report."""

    __tablename__ = "mt5_event"
    __table_args__ = (
        Index("ix_mt5_event_link_kind_received", "link_id", "kind", "received_at"),
    )

    link_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("mt5_link.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[Mt5EventKind] = mapped_column(
        enum_column(Mt5EventKind, name="mt5_event_kind"), nullable=False
    )
    payload: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    received_at: Mapped[dt.datetime] = mapped_column(
        Timestamp, nullable=False, server_default=text("now()")
    )
    processed_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
