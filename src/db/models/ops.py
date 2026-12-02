"""Operational tables: market metadata, daily counters, outbox, audit, idempotency."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Amount, ExternalId, Symbol, Timestamp, Usd, enum_column
from src.domain.enums import (
    AuditActor,
    ExchangeCode,
    NotificationKind,
    NotificationTransport,
    OutboxStatus,
)


class SymbolCache(Base, IdMixin, TimestampMixin):
    """Per-venue market metadata.

    Persisted rather than held in memory so the pre-trade validity checks still
    work -- fail-closed, with a staleness flag -- when ``load_markets`` fails.
    Not owner-scoped: market structure belongs to the venue, not to a person.

    The reference project fabricated these values on failure, returning a tick
    size of 0.0001 for every symbol including BTC. Every downstream number was
    then wrong, silently.
    """

    __tablename__ = "symbol_cache"
    __table_args__ = (
        UniqueConstraint(
            "exchange_code", "exchange_symbol", name="uq_symbol_cache_exchange_code_exchange_symbol"
        ),
        CheckConstraint("tick_size > 0 AND step_size > 0", name="sizes_positive"),
        CheckConstraint("contract_size > 0", name="contract_size_positive"),
        Index("ix_symbol_cache_canonical_symbol", "canonical_symbol"),
    )

    exchange_code: Mapped[ExchangeCode] = mapped_column(
        enum_column(ExchangeCode, name="symbol_exchange_code"), nullable=False
    )
    exchange_symbol: Mapped[str] = mapped_column(Symbol, nullable=False)
    canonical_symbol: Mapped[str] = mapped_column(Symbol, nullable=False)

    base_asset: Mapped[str] = mapped_column(String(24), nullable=False)
    quote_asset: Mapped[str] = mapped_column(String(24), nullable=False)
    settle_asset: Mapped[str | None] = mapped_column(String(24))

    #: Units of the base asset per contract. Ignoring it -- as the reference did
    #: -- sends a base-coin quantity where the venue expects contracts.
    contract_size: Mapped[Decimal] = mapped_column(
        Amount, nullable=False, default=Decimal("1"), server_default=text("1")
    )
    tick_size: Mapped[Decimal] = mapped_column(Amount, nullable=False)
    step_size: Mapped[Decimal] = mapped_column(Amount, nullable=False)
    min_qty: Mapped[Decimal | None] = mapped_column(Amount)
    max_qty: Mapped[Decimal | None] = mapped_column(Amount)
    min_notional: Mapped[Decimal | None] = mapped_column(Usd)
    max_notional: Mapped[Decimal | None] = mapped_column(Usd)

    price_precision: Mapped[int | None] = mapped_column(Integer)
    amount_precision: Mapped[int | None] = mapped_column(Integer)
    max_leverage: Mapped[int | None] = mapped_column(Integer)

    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    fetched_at: Mapped[dt.datetime] = mapped_column(
        Timestamp, nullable=False, server_default=text("now()")
    )


class DailyStat(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """Per-account, per-day counters -- and the serialization point for the gates.

    Every pre-trade check takes ``SELECT ... FOR UPDATE`` on this row first. One
    lock, O(1) counters, and the max-positions check runs inside it. That is what
    makes "two signals arrive at once" boring instead of a race.

    ``stat_date`` is a calendar date in the profile's timezone, not UTC: a daily
    loss limit should reset at the owner's midnight.
    """

    __tablename__ = "daily_stat"
    __table_args__ = (
        UniqueConstraint(
            "exchange_account_id", "stat_date", name="uq_daily_stat_exchange_account_id_stat_date"
        ),
        CheckConstraint(
            "sl_count >= 0 AND tp_count >= 0 AND trades_opened >= 0",
            name="counters_non_negative",
        ),
    )

    exchange_account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="CASCADE"), nullable=False
    )
    stat_date: Mapped[dt.date] = mapped_column(nullable=False)
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Asia/Tehran", server_default="Asia/Tehran"
    )

    sl_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    tp_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    trades_opened: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    realized_pnl_usd: Mapped[Decimal] = mapped_column(
        Usd, nullable=False, default=Decimal("0"), server_default=text("0")
    )
    fees_usd: Mapped[Decimal] = mapped_column(
        Usd, nullable=False, default=Decimal("0"), server_default=text("0")
    )


class DailyCounter(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """A named per-day counter that has to survive a restart.

    Built for the LLM call ceiling, which until now lived in a process-local
    integer. That is fine right up until the process restarts: the counter goes
    back to zero, and a "one thousand a day" limit becomes unbounded on exactly
    the day something is wrong enough to be restarting the bot repeatedly. The
    limit exists to bound spend *and* blast radius, and neither bound survived
    in memory.

    Deliberately generic rather than an ``llm_calls_today`` column somewhere.
    ``daily_stat`` is per exchange account and this is not about an account;
    ``system_state`` is a singleton with no notion of a day. Any future
    per-owner, per-day ceiling belongs here rather than growing a third shape.

    ``day`` is a calendar date in the owner's zone, like ``daily_stat.stat_date``
    and for the same reason: a daily limit should reset at the owner's midnight,
    not at UTC's.
    """

    __tablename__ = "daily_counter"
    __table_args__ = (
        UniqueConstraint("owner_id", "name", "day", name="uq_daily_counter_owner_id_name_day"),
        CheckConstraint("count >= 0", name="counter_non_negative"),
    )

    name: Mapped[str] = mapped_column(String(64), nullable=False)
    day: Mapped[dt.date] = mapped_column(nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))


class NotificationOutbox(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """Transactional outbox.

    A notification row is written in the *same transaction* as the state change
    it describes. That removes both failure modes the reference had: telling the
    owner about a trade that then rolled back, and opening a position silently
    because the send failed.
    """

    __tablename__ = "notification_outbox"
    __table_args__ = (
        # Dedupe key is nullable and unique-when-present, so "TP1 hit on trade 42"
        # can be made idempotent while ad-hoc messages stay unconstrained.
        Index(
            "uq_notification_outbox_dedupe_key",
            "dedupe_key",
            unique=True,
            postgresql_where=text("dedupe_key IS NOT NULL"),
        ),
        Index(
            "ix_notification_outbox_due",
            "next_attempt_at",
            postgresql_where=text("status IN ('pending', 'failed')"),
        ),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
    )

    kind: Mapped[NotificationKind] = mapped_column(
        enum_column(NotificationKind, name="notification_kind"), nullable=False
    )
    transport: Mapped[NotificationTransport] = mapped_column(
        enum_column(NotificationTransport, name="notification_transport"),
        nullable=False,
        default=NotificationTransport.TELEGRAM,
        server_default=NotificationTransport.TELEGRAM.value,
    )
    payload: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    dedupe_key: Mapped[str | None] = mapped_column(String(128))

    status: Mapped[OutboxStatus] = mapped_column(
        enum_column(OutboxStatus, name="outbox_status"),
        nullable=False,
        default=OutboxStatus.PENDING,
        server_default=OutboxStatus.PENDING.value,
    )
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    next_attempt_at: Mapped[dt.datetime] = mapped_column(
        Timestamp, nullable=False, server_default=text("now()")
    )
    last_error: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)

    correlation_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))


class AuditLog(Base, IdMixin, OwnerScopedMixin):
    """Who changed what, and to what.

    Anything that moves money or changes a risk setting leaves a row. Cheap to
    write, and the only way to answer "why did the size change last Tuesday"
    after the fact.
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_entity", "entity_type", "entity_id", "created_at"),
        Index("ix_audit_log_owner_id_created_at", "owner_id", "created_at"),
    )

    actor: Mapped[AuditActor] = mapped_column(
        enum_column(AuditActor, name="audit_actor"), nullable=False
    )
    #: The admin or user who acted, when it is a person rather than the system.
    actor_owner_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("owner.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[int | None] = mapped_column(BigInteger)

    before: Mapped[dict | None] = mapped_column(JSONB)
    after: Mapped[dict | None] = mapped_column(JSONB)

    correlation_id: Mapped[str | None] = mapped_column(UUID(as_uuid=False))
    created_at: Mapped[dt.datetime] = mapped_column(
        Timestamp, nullable=False, server_default=text("now()")
    )


class IdempotencyKey(Base, TimestampMixin):
    """Replay protection for mutating API calls.

    A Mini App on a phone will double-tap. Without this, "close 50%" closes the
    whole position.
    """

    __tablename__ = "idempotency_key"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    endpoint: Mapped[str] = mapped_column(String(128), nullable=False)
    #: Hash of the request body. A repeated key with a *different* body is a bug
    #: in the caller, not a retry, and must be rejected rather than served the
    #: cached response.
    request_hash: Mapped[str] = mapped_column(ExternalId, nullable=False)
    response_json: Mapped[dict | None] = mapped_column(JSONB)
