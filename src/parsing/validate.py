"""Stage three: hold the model's answer to rules it cannot argue with.

The model proposes; this decides. Nothing reaches the risk engine without
passing through here, and no field is trusted because the model was confident
about it.

Two checks carry almost all the weight.

**A missing stop or target is the profile's default, not an invention.** The
parser cannot know which profile will route the signal, so it hands a complete
message on; the planner uses the owner's explicit default -- a percentage on a
crypto venue, pips on a broker -- and says so in the registration warning. The
old rule refused the whole message, which meant a channel that draws its stop
on an attached chart could never trade. The default is the owner's number, not
a model's guess.

**Geometry failure is fatal, not corrected.** For a long, ``stop < entry <
targets``; for a short, the reverse. Five messages in the corpus contradict
themselves: decimal typos, a short whose stop sits under its entry, a mangled
target line. One of them, read literally at 10x, is a buy-limit an order of
magnitude above market -- which fills instantly -- with a stop 90% away. There
is no repair for that which does not involve guessing which half is wrong, and
guessing wrong is a leveraged position facing the wrong way.

The same rules ran against the deterministic parser this file replaced, and they
are unchanged. That is the point: swapping who reads the message must not change
what the system is willing to act on.
"""

from __future__ import annotations

from decimal import Decimal

from src.domain.enums import EntryOrderType, Side, SignalType
from src.domain.signal import EntryZone
from src.parsing.models import Extraction, Rejection, replace_extraction
from src.parsing.reasons import RejectCode

#: Sanity bound on leverage a message may ask for. The risk profile caps this
#: again downstream -- ``resolve_leverage`` takes ``min(chosen, max_leverage)``
#: whatever mode it is in -- so this is only here to reject nonsense early.
MAX_LEVERAGE_HINT = 200

#: Words a model has mistaken for a ticker in an entry-only post ("#Buy 3774").
#: They are directions, never symbols; without this the canonicaliser invented
#: ``BUY/USDT:USDT`` and the card looked like a signal from a coin called BUY.
_DIRECTION_WORDS = frozenset(
    {"BUY", "SELL", "LONG", "SHORT", "BUY NOW", "SELL NOW", "خرید", "فروش", "لانگ", "شورت"}
)


def check_geometry(
    side: Side,
    entries: tuple[EntryZone, ...],
    targets: tuple[Decimal, ...],
    stop: Decimal,
) -> Rejection | None:
    """Refuse a signal whose own numbers contradict its stated direction."""
    reference = entries[0].resolve(side) if entries else None
    if reference is None:
        return _stop_against_targets(side, targets, stop)

    if side is Side.LONG and stop >= reference:
        return Rejection(
            RejectCode.STOP_WRONG_SIDE, f"long with stop {stop} at or above entry {reference}"
        )
    if side is Side.SHORT and stop <= reference:
        return Rejection(
            RejectCode.STOP_WRONG_SIDE, f"short with stop {stop} at or below entry {reference}"
        )

    for target in targets:
        if side is Side.LONG and target <= reference:
            return Rejection(
                RejectCode.TARGET_WRONG_SIDE,
                f"long with target {target} at or below entry {reference}",
            )
        if side is Side.SHORT and target >= reference:
            return Rejection(
                RejectCode.TARGET_WRONG_SIDE,
                f"short with target {target} at or above entry {reference}",
            )
    return None


def _stop_against_targets(
    side: Side, targets: tuple[Decimal, ...], stop: Decimal
) -> Rejection | None:
    """A market entry has no entry price, so the stop is judged by the targets."""
    for target in targets:
        if side is Side.LONG and stop >= target:
            return Rejection(
                RejectCode.STOP_WRONG_SIDE, f"long with stop {stop} at or above target {target}"
            )
        if side is Side.SHORT and stop <= target:
            return Rejection(
                RejectCode.STOP_WRONG_SIDE, f"short with stop {stop} at or below target {target}"
            )
    return None


def check_entry_spread(
    side: Side, entries: tuple[EntryZone, ...], stop: Decimal
) -> Rejection | None:
    """Refuse a ladder whose rungs are further apart than the stop is away.

    A second reading of the decimal-typo case, and it catches one the direction
    test alone does not: entries that are internally consistent with the side
    but scattered so widely that the furthest rung sits past the stop. Filling
    that rung would open a position already beyond its own stop.
    """
    if len(entries) < 2:
        return None
    prices = [zone.resolve(side) for zone in entries]
    worst = min(prices) if side is Side.LONG else max(prices)
    if side is Side.LONG and worst <= stop:
        return Rejection(
            RejectCode.ENTRY_PAST_STOP, f"long ladder reaches {worst}, at or below stop {stop}"
        )
    if side is Side.SHORT and worst >= stop:
        return Rejection(
            RejectCode.ENTRY_PAST_STOP, f"short ladder reaches {worst}, at or above stop {stop}"
        )
    return None


#: How far an entry rung may sit from the first one before it is read as a typo.
#: "Entry1 : 0.0055 | Entry2 : 0.053" is a missing zero, and sized as written it
#: is a stop-market order ten times above the market plus a weighted entry
#: nowhere near either price.
MAX_ENTRY_SPREAD_PCT = Decimal(25)


def infer_side(
    entries: tuple[EntryZone, ...], targets: tuple[Decimal, ...], stop: Decimal | None
) -> Side | None:
    """The direction the numbers themselves state, when all three agree.

    "HYPE | Entry 83.064 | TP 82.212 81.423 | SL 84.156" never says short, and
    every other reader of that message knows it is one. Only when entry, stop
    and *every* target are written and consistent: a stop below the entry with
    every target above it is a long, the mirror image a short, and anything
    less than that is not an answer. Never from an emoji, never from a partial
    set of numbers.
    """
    if not entries or not targets or stop is None:
        return None
    entry = entries[0].price
    if stop < entry and all(target > entry for target in targets):
        return Side.LONG
    if stop > entry and all(target < entry for target in targets):
        return Side.SHORT
    return None


def _prune_entries(proposed: Extraction) -> Extraction:
    """Drop entry rungs that cannot mean what they say.

    Two failures, both observed in production:

    * a rung more than :data:`MAX_ENTRY_SPREAD_PCT` from the first is a typo --
      "Entry1 : 0.0055 | Entry2 : 0.053" is a lost zero, and sized as written it
      is a stop-market order ten times above the market;
    * a rung *identical* to an earlier one is the model hedging its reading of
      one written number ("Entry:01609" came back as 0.1609 twice). Under the
      one-trade-per-rung execution that two identical rungs would become two
      identical trades -- twice the risk for one line of the channel's text.
    """
    if len(proposed.entries) < 2:
        return proposed
    first = proposed.entries[0].price
    kept: list[EntryZone] = []
    notes: list[str] = []
    for zone in proposed.entries:
        if zone in kept:
            notes.append(f"duplicate entry {zone.price} dropped")
            continue
        if abs(zone.price - first) / first * 100 > MAX_ENTRY_SPREAD_PCT:
            notes.append(
                f"entry {zone.price} dropped: more than {MAX_ENTRY_SPREAD_PCT}% from the first"
            )
            continue
        kept.append(zone)
    if len(kept) == len(proposed.entries):
        return proposed
    return replace_extraction(proposed, entries=tuple(kept)).with_note("; ".join(notes))


def _prune_targets(proposed: Extraction, reference: Decimal | None) -> Extraction:
    """Drop the targets on the wrong side, when the rest of the signal agrees.

    "Target 2 : 1193" on a short at 13.25 is 11.93 with a lost dot. v2 refused
    the whole signal for it. The side is trusted only when the stop agrees with
    it and at least one target does too; if *every* target is on the wrong
    side, the side is what is wrong, and the signal is refused below.
    """
    if proposed.side is None or not proposed.take_profits:
        return proposed
    long = proposed.side is Side.LONG
    pivot = reference if reference is not None else proposed.stop_loss
    if pivot is None:
        return proposed
    kept = tuple(
        target for target in proposed.take_profits if (target > pivot if long else target < pivot)
    )
    if not kept or len(kept) == len(proposed.take_profits):
        return proposed
    dropped = [str(target) for target in proposed.take_profits if target not in kept]
    return replace_extraction(proposed, take_profits=kept).with_note(
        f"targets {', '.join(dropped)} dropped: on the wrong side of the entry"
    )


def validate(proposed: Extraction) -> Extraction:
    """Return ``proposed`` completed where the numbers allow, or with the reason it cannot be traded.

    Management messages pass through untouched: they are not open signals, so
    the geometry rules do not apply, and which position they refer to is
    resolved downstream where the open trades are known.

    Two things are *completed* here, deterministically and with a note each,
    because the model is asked not to guess them: a side that the entry, stop
    and targets state together (:func:`infer_side`), and a market entry for a
    signal that gives a stop and targets but no entry and no limit (the
    channel's "enter now" -- "Useless | Short | Tp ... | Sl 0.17").
    """
    if proposed.rejection is not None:
        return proposed
    if proposed.signal_type is not SignalType.OPEN:
        return proposed

    if proposed.symbol_raw is None:
        return proposed.with_rejection(RejectCode.NO_SYMBOL, "no coin named")
    if proposed.symbol_raw.strip().upper() in _DIRECTION_WORDS:
        proposed = replace_extraction(proposed, symbol_raw=None).with_note(
            "the direction word was not a symbol"
        )
        return proposed.with_rejection(RejectCode.NO_SYMBOL, "no coin named")

    proposed = _prune_entries(proposed)

    if proposed.side is None:
        inferred = infer_side(proposed.entries, proposed.take_profits, proposed.stop_loss)
        if inferred is None:
            return proposed.with_rejection(RejectCode.NO_SIDE, "no direction stated")
        proposed = replace_extraction(proposed, side=inferred).with_note(
            f"direction {inferred.value} read from the entry, stop and targets"
        )
    side = proposed.side
    assert side is not None  # narrowed above

    # A missing stop is not a refusal: the profile's default (percent on a
    # crypto venue, pips on a broker) supplies it at planning time. The parser
    # cannot know the profile, so it hands the signal on complete and the
    # planner decides.

    if not proposed.entries and proposed.order_type is None and proposed.take_profits:
        proposed = replace_extraction(proposed, order_type=EntryOrderType.MARKET).with_note(
            "no entry price and no limit: entered at market"
        )
    market = proposed.order_type is EntryOrderType.MARKET
    if not proposed.entries and not market:
        return proposed.with_rejection(RejectCode.NO_ENTRY, "no entry price and not a market order")
    if proposed.leverage is not None and not 1 <= proposed.leverage <= MAX_LEVERAGE_HINT:
        return proposed.with_rejection(
            RejectCode.BAD_LEVERAGE, f"leverage {proposed.leverage} out of range"
        )

    # A market entry's written price is where the market was, and may itself
    # carry the typo ("MARKET : 0.004685" for 0.04685). Its geometry is the
    # stop against the targets; the planner measures the real price against
    # both when it sizes.
    reference = None if market else proposed.entries[0].resolve(side)
    proposed = _prune_targets(proposed, reference)

    stop = proposed.stop_loss
    if stop is not None:
        geometry = check_geometry(
            side, () if market else proposed.entries, proposed.take_profits, stop
        )
        if geometry is not None:
            return proposed.with_rejection(geometry.code, geometry.detail)

        if not market:
            spread = check_entry_spread(side, proposed.entries, stop)
            if spread is not None:
                return proposed.with_rejection(spread.code, spread.detail)

    return proposed


__all__ = [
    "MAX_ENTRY_SPREAD_PCT",
    "MAX_LEVERAGE_HINT",
    "check_entry_spread",
    "check_geometry",
    "infer_side",
    "validate",
]
