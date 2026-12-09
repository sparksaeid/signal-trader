"""What a parsed message is, independent of who parsed it.

Shared by the prefilter, the model adapter and the validator so that none of
them has to import another's module to describe a result.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from src.domain.enums import EntryOrderType, Language, ParserKind, Side, SignalType
from src.domain.signal import EntryZone, SignalIntent
from src.parsing.llm.port import LLMUsage


@dataclass(frozen=True, slots=True)
class Rejection:
    """Why this message produced no tradable signal.

    Usually not an error: most messages in a signal channel are advertising,
    chat, or notes about a position that already exists.
    """

    code: str
    detail: str


@dataclass(frozen=True, slots=True)
class Extraction:
    """One message, read.

    ``parser`` records which path produced it, so a shift in quality can be
    attributed rather than guessed at.
    """

    signal_type: SignalType = SignalType.UNKNOWN
    symbol_raw: str | None = None
    side: Side | None = None
    entries: tuple[EntryZone, ...] = ()
    take_profits: tuple[Decimal, ...] = ()
    stop_loss: Decimal | None = None
    leverage: int | None = None
    order_type: EntryOrderType | None = None
    #: What the channel suggested risking. Recorded, then ignored -- position
    #: size belongs to the risk engine, and a channel proposing 14% of capital
    #: at 75x is exactly the advice this system exists not to take.
    capital_pct: Decimal | None = None
    #: The model's own confidence, 0..1. Selects between "trade it" and "ask the
    #: owner" -- never between "trade it" and "trade it more carefully".
    confidence: Decimal = Decimal(0)
    language: Language = Language.FA
    parser: ParserKind = ParserKind.LLM
    parser_version: str | None = None
    #: What the model call cost, when there was one. Recorded because
    #: ``parsed_signal`` has columns for it and because "the LLM got slow" is
    #: otherwise invisible until someone notices signals arriving late.
    usage: LLMUsage | None = None
    #: The provider's raw payload, kept for replay and for the eval corpus.
    raw_payload: dict | None = None
    rejection: Rejection | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def complete(self) -> bool:
        """Everything execution needs, with nothing left to infer.

        A missing stop or target is no longer incomplete: the profile's default
        fills it at planning time (percent on a crypto venue, pips on a broker).
        The parser cannot know which profile will route the signal, so it leaves
        that decision to the planner.
        """
        return (
            self.rejection is None
            and self.signal_type is SignalType.OPEN
            and self.symbol_raw is not None
            and self.side is not None
            and bool(self.entries or self.order_type is EntryOrderType.MARKET)
        )

    def with_rejection(self, code: str, detail: str) -> Extraction:
        return replace_extraction(self, rejection=Rejection(code, detail))

    def with_note(self, note: str) -> Extraction:
        return replace_extraction(self, notes=(*self.notes, note))

    def to_intent(self, symbol_canonical: str) -> SignalIntent:
        """Hand off to the risk engine, which knows nothing about parsing."""
        if self.side is None:
            raise ValueError("cannot build an intent without a side")
        return SignalIntent(
            symbol=symbol_canonical,
            side=self.side,
            entries=self.entries,
            take_profits=self.take_profits,
            stop_loss=self.stop_loss,
            leverage=self.leverage,
            signal_type=self.signal_type,
            confidence=self.confidence,
            market_entry=self.order_type is EntryOrderType.MARKET,
            source={"parser": self.parser.value, "capital_pct": str(self.capital_pct or "")},
        )


def replace_extraction(base: Extraction, **changes: object) -> Extraction:
    """``dataclasses.replace`` for a slotted frozen class, typed for mypy."""
    fields: dict[str, object] = {
        "signal_type": base.signal_type,
        "symbol_raw": base.symbol_raw,
        "side": base.side,
        "entries": base.entries,
        "take_profits": base.take_profits,
        "stop_loss": base.stop_loss,
        "leverage": base.leverage,
        "order_type": base.order_type,
        "capital_pct": base.capital_pct,
        "confidence": base.confidence,
        "language": base.language,
        "parser": base.parser,
        "parser_version": base.parser_version,
        "usage": base.usage,
        "raw_payload": base.raw_payload,
        "rejection": base.rejection,
        "notes": base.notes,
    }
    fields.update(changes)
    return Extraction(**fields)  # type: ignore[arg-type]


__all__ = ["Extraction", "Rejection", "replace_extraction"]
