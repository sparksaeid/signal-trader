"""Parsed signals and their price targets.

Entries and take-profits are **rows**, not columns. The reference schema had
``tp1``..``tp10`` repeated three times over (price, volume, order id) -- thirty
columns encoding a list, which is why one of them silently placed only the first
two targets on the exchange while recording all ten in the database.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Amount, Pct, Symbol, Timestamp, Usd, enum_column
from src.domain.enums import (
    EntryOrderType,
    Language,
    ParserKind,
    Side,
    SignalType,
    TargetKind,
)


class ParsedSignal(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """The structured interpretation of one raw message.

    One parse per message, enforced by the unique FK: re-parsing replaces the
    row rather than accumulating alternatives, so "what did we think this
    message said" always has exactly one answer.
    """

    __tablename__ = "parsed_signal"
    __table_args__ = (
        UniqueConstraint("raw_message_id", name="uq_parsed_signal_raw_message_id"),
        CheckConstraint("confidence >= 0 AND confidence <= 1", name="confidence_range"),
        Index("ix_parsed_signal_owner_id_created_at", "owner_id", "created_at"),
        Index("ix_parsed_signal_symbol_canonical_created_at", "symbol_canonical", "created_at"),
    )

    raw_message_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("raw_message.id", ondelete="CASCADE"), nullable=False
    )

    signal_type: Mapped[SignalType] = mapped_column(
        enum_column(SignalType, name="signal_type"),
        nullable=False,
        default=SignalType.UNKNOWN,
    )

    #: What the channel wrote, kept verbatim for debugging the normaliser.
    symbol_raw: Mapped[str | None] = mapped_column(String(64))
    #: ccxt unified swap form, e.g. ``BTC/USDT:USDT``. Null when unparseable.
    symbol_canonical: Mapped[str | None] = mapped_column(Symbol)
    side: Mapped[Side | None] = mapped_column(enum_column(Side, name="signal_side"))

    stop_loss: Mapped[Decimal | None] = mapped_column(Amount)
    leverage_hint: Mapped[int | None] = mapped_column(Integer)
    #: ``market`` means "enter now": any price written beside it is where the
    #: market was when the channel posted, not an order price. Null when the
    #: message did not say.
    entry_type: Mapped[EntryOrderType | None] = mapped_column(
        enum_column(EntryOrderType, name="signal_entry_type")
    )

    #: For ``PARTIAL_CLOSE``: how much of the position the channel says to close.
    close_pct: Mapped[Decimal | None] = mapped_column(Pct)
    #: For ``UPDATE_SL``: the new stop.
    new_sl: Mapped[Decimal | None] = mapped_column(Amount)
    #: Which earlier signal a close/update refers to, when we could resolve it.
    #: Null with a non-OPEN type means the reference was ambiguous, and the
    #: system asks rather than guessing which position to touch.
    reference_signal_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("parsed_signal.id", ondelete="SET NULL")
    )

    confidence: Mapped[Decimal] = mapped_column(Amount, nullable=False, default=Decimal("0"))
    language: Mapped[Language | None] = mapped_column(enum_column(Language, name="signal_language"))
    reject_reason: Mapped[str | None] = mapped_column(String(128))

    #: Why this signal reached no account at all, when it reached none.
    #:
    #: **Distinct from ``reject_reason``, and the difference matters.** That one
    #: means the parse itself was refused -- no stop, contradictory geometry, not
    #: a signal. This one means the parse was fine and there was nowhere to send
    #: it: the channel is switched off, its mode has no account configured, live
    #: trading is not armed. One is about the message, the other about the
    #: settings, and they send the owner to completely different screens.
    #:
    #: Recorded because a signal that routes nowhere creates no trade, and an
    #: outcome is read off trade rows -- so without this the Mini App had a
    #: signal with no outcomes and no way to say why, and drew it as "refused"
    #: with the reason left blank. The router computed the reason and logged it.
    route_denial_code: Mapped[str | None] = mapped_column(String(64))
    route_denial_detail: Mapped[str | None] = mapped_column(Text)

    # ------------------------------------------------------------ provenance
    parser: Mapped[ParserKind] = mapped_column(
        enum_column(ParserKind, name="parser_kind"), nullable=False, default=ParserKind.REGEX
    )
    #: Bumped whenever the regex pack or the prompt changes, so a shift in parse
    #: quality can be attributed instead of guessed at.
    parser_version: Mapped[str | None] = mapped_column(String(32))
    llm_model: Mapped[str | None] = mapped_column(String(64))
    llm_latency_ms: Mapped[int | None] = mapped_column(Integer)
    llm_input_tokens: Mapped[int | None] = mapped_column(Integer)
    llm_output_tokens: Mapped[int | None] = mapped_column(Integer)
    llm_cost_usd: Mapped[Decimal | None] = mapped_column(Usd)

    #: When any resting entry order derived from this signal should be abandoned.
    expires_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    #: The full extractor output, kept for replay and for the eval corpus.
    raw_json: Mapped[dict | None] = mapped_column(JSONB)
    notes: Mapped[str | None] = mapped_column(Text)

    @property
    def is_actionable(self) -> bool:
        """An OPEN signal with everything execution actually needs."""
        return (
            self.signal_type is SignalType.OPEN
            and self.symbol_canonical is not None
            and self.side is not None
        )


class SignalTarget(Base, IdMixin):
    """One entry price or one take-profit price.

    ``price_hi`` carries an entry *zone* ("enter between 45000 and 45200"), which
    the reference LLM prompt explicitly discarded by asking for a single number.
    """

    __tablename__ = "signal_target"
    __table_args__ = (
        UniqueConstraint(
            "parsed_signal_id",
            "kind",
            "seq",
            name="uq_signal_target_parsed_signal_id_kind_seq",
        ),
        CheckConstraint("price > 0", name="price_positive"),
        CheckConstraint("price_hi IS NULL OR price_hi >= price", name="price_hi_gte_price"),
        CheckConstraint("seq >= 1", name="seq_min"),
    )

    parsed_signal_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("parsed_signal.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[TargetKind] = mapped_column(
        enum_column(TargetKind, name="target_kind"), nullable=False
    )
    #: 1-based, in the order the channel listed them.
    seq: Mapped[int] = mapped_column(SmallInteger, nullable=False)

    price: Mapped[Decimal] = mapped_column(Amount, nullable=False)
    #: Upper bound of an entry zone; null for a single price.
    price_hi: Mapped[Decimal | None] = mapped_column(Amount)
