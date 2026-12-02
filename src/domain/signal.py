"""What a signal asks for, as a pure value object.

The parser (phase 4) produces one of these; the risk engine consumes it. Neither
knows about the other, and neither touches the database -- which is what lets the
whole sizing pipeline be tested with plain values and no fixtures.

An entry is a :class:`EntryZone` rather than a price because channels write
zones: "enter between 45000 and 45200". The reference project's LLM prompt asked
for a single number and threw the range away, which quietly turned every zone
signal into a limit order at one edge of it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from src.domain.enums import EntryMode, Side, SignalType
from src.domain.money import ONE, ZERO


@dataclass(frozen=True, slots=True)
class EntryZone:
    """One entry price, or a range the channel is willing to enter within."""

    price: Decimal
    price_hi: Decimal | None = None

    def __post_init__(self) -> None:
        if self.price <= ZERO:
            raise ValueError(f"entry price must be positive, got {self.price}")
        if self.price_hi is not None and self.price_hi < self.price:
            raise ValueError(f"entry zone is inverted: {self.price} .. {self.price_hi}")

    @property
    def is_zone(self) -> bool:
        return self.price_hi is not None and self.price_hi != self.price

    @property
    def low(self) -> Decimal:
        return self.price

    @property
    def high(self) -> Decimal:
        return self.price_hi if self.price_hi is not None else self.price

    def resolve(self, side: Side) -> Decimal:
        """Collapse a zone to the single price we will actually order at.

        The conservative edge of the range: the low for a long, the high for a
        short. Taking the midpoint would look fairer and be worse -- it asks for
        a fill the channel never promised, and on a zone that the market only
        clips the edge of, it simply does not fill.
        """
        if not self.is_zone:
            return self.price
        return self.low if side is Side.LONG else self.high


@dataclass(frozen=True, slots=True)
class SignalIntent:
    """A trade a channel is asking for, before any of our rules are applied.

    Deliberately dumb: it carries what was said, not what we will do about it.
    Every decision -- which entries to use, how large, whether at all -- belongs
    to the risk engine and the gates, where it can be explained afterwards.
    """

    symbol: str
    side: Side
    entries: tuple[EntryZone, ...] = ()
    take_profits: tuple[Decimal, ...] = ()
    stop_loss: Decimal | None = None
    #: What the channel asked for. The profile decides whether to honour it.
    leverage: int | None = None
    signal_type: SignalType = SignalType.OPEN
    confidence: Decimal = Decimal(1)
    #: For a partial close.
    close_pct: Decimal | None = None
    #: For a stop update.
    new_stop_loss: Decimal | None = None
    #: "Enter now". Any entry price the channel wrote beside it is where the
    #: market was when it posted -- a reference to measure drift against, not
    #: a price to order at.
    market_entry: bool = False
    source: dict[str, object] = field(default_factory=dict)

    @property
    def is_open(self) -> bool:
        return self.signal_type is SignalType.OPEN

    def entry_prices(self, mode: EntryMode) -> tuple[Decimal, ...]:
        """The entries this profile will actually place, resolved to prices.

        ``FIRST_ONLY`` is the default because most channels list their entries
        best-first, and a ladder into a signal that never comes back is a
        position built at the worst price in the list.
        """
        if not self.entries:
            return ()
        if mode is EntryMode.FIRST_ONLY:
            return (self.entries[0].resolve(self.side),)
        if mode is EntryMode.AVERAGE:
            # One order, at the average of what was offered.
            total = sum((zone.resolve(self.side) for zone in self.entries), ZERO)
            return (total / Decimal(len(self.entries)),)
        return tuple(zone.resolve(self.side) for zone in self.entries)


def split_by_entry(
    intent: SignalIntent,
    *,
    max_entries: int,
    allocation: tuple[Decimal, ...],
) -> tuple[tuple[SignalIntent, Decimal], ...]:
    """One trade per entry rung, each carrying its share of the risk budget.

    The client's reading of a tiered signal, fixed 2026-09-29: two entry points
    are two trades, each with its own stop and its own targets, not two legs of
    one position. The risk budget splits with the profile's entry allocation
    (66/33 by default) so the signal in total risks what the profile says --
    each rung sized at *its share of the risk* is the same rule the channel
    multiplier follows, where a multiplier scales ``risk_value`` and every
    downstream number follows.

    ``entry_seq``/``entry_total`` land in ``source`` so the executor, the
    notifications and the trade row can all say "پله ۱ از ۲" without
    recomputing it. A market entry has no rungs to split, and neither does a
    single-entry signal; both come back untouched with a share of one.
    """
    if intent.market_entry or len(intent.entries) <= 1:
        return ((intent, ONE),)

    rungs = intent.entries[: max(1, max_entries)] if max_entries > 0 else intent.entries[:1]
    shares = [share for share in allocation[: len(rungs)] if share > ZERO]
    if len(shares) != len(rungs):
        # The profile's allocation does not cover these rungs (an edited
        # profile, a hand-built intent). Equal shares are the only split that
        # cannot silently favour one rung.
        shares = [ONE] * len(rungs)
    total = sum(shares, ZERO)

    split: list[tuple[SignalIntent, Decimal]] = []
    for index, (zone, share) in enumerate(zip(rungs, shares, strict=True), start=1):
        sub = SignalIntent(
            symbol=intent.symbol,
            side=intent.side,
            entries=(zone,),
            take_profits=intent.take_profits,
            stop_loss=intent.stop_loss,
            leverage=intent.leverage,
            signal_type=intent.signal_type,
            confidence=intent.confidence,
            market_entry=intent.market_entry,
            source={
                **intent.source,
                "entry_seq": index,
                "entry_total": len(rungs),
            },
        )
        split.append((sub, share / total))
    return tuple(split)
