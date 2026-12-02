"""The take-profit ladder, and the trailing rules that move the stop.

Two jobs, both pure.

**The ladder.** Targets are sized from *filled* quantity, not planned, and
re-derived on every entry fill. A partially filled entry with reduce-only orders
sized for the full position is the reference project's bug: the venue rejects the
oversized leg, or -- worse, on a venue that does not check -- the leg flips the
position instead of closing it.

**The trailing rules.** The client-approved behaviour from the MT5 project is
"on TP1 move the stop to entry; on TP2 move it to TP1". That is expressed as data
in ``risk_profile.trailing_rules``, not as code, so a different scheme is a
settings change rather than a release. This module is the interpreter, and it is
deliberately strict: a rule it does not recognise is ignored and reported, never
guessed at. A misread trailing rule moves a real stop.

The invariant that governs all of it: **a stop only ever moves toward profit.**
Every proposed move is checked against the current stop, and a move that would
widen the risk is refused. Nothing else in the file matters as much -- the whole
point of trailing is to reduce risk, and a rule that increases it is a bug
wearing the costume of a feature.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from src.domain.deny import DenyCode, TradeDeniedError
from src.domain.enums import LegKind, Side
from src.domain.money import (
    HUNDRED,
    ZERO,
    Market,
    PriceKind,
    RoundDir,
    percent_of,
    round_amount,
    round_price,
)


@dataclass(frozen=True, slots=True)
class TargetLeg:
    """One rung: where it closes, how much, and which share of the position."""

    index: int
    price: Decimal
    qty: Decimal
    share_pct: Decimal


def order_targets(targets: tuple[Decimal, ...], side: Side) -> tuple[Decimal, ...]:
    """Sort targets into the order they will be reached.

    Ascending for a long, descending for a short. Channels do occasionally list
    them out of order, and a ladder that is out of order assigns the largest
    share to the wrong rung.
    """
    return tuple(sorted(targets, reverse=side is Side.SHORT))


def validate_targets(
    targets: tuple[Decimal, ...], side: Side, entry: Decimal, stop: Decimal
) -> None:
    """Refuse a ladder that does not run in the trade's direction.

    Checked against the entry rather than only against each other: a "target"
    on the wrong side of the entry is a loss dressed as a gain, and it would
    close the position the moment it is opened.
    """
    for price in targets:
        if side is Side.LONG and price <= entry:
            raise TradeDeniedError(
                DenyCode.TARGETS_INCONSISTENT, target=str(price), entry=str(entry), side=side.value
            )
        if side is Side.SHORT and price >= entry:
            raise TradeDeniedError(
                DenyCode.TARGETS_INCONSISTENT, target=str(price), entry=str(entry), side=side.value
            )
    if side is Side.LONG and stop >= entry:
        raise TradeDeniedError(DenyCode.INVALID_STOP, entry=str(entry), stop=str(stop))
    if side is Side.SHORT and stop <= entry:
        raise TradeDeniedError(DenyCode.INVALID_STOP, entry=str(entry), stop=str(stop))


def trigger_passed(side: Side, kind: LegKind, trigger: Decimal, mark: Decimal) -> bool:
    """Is this trigger's run already over because the market crossed it?

    A trigger rests on the *far* side of the current price and fires when the
    price reaches it: a take-profit that way, a stop the other way, so a
    short's target and a short's stop sit on opposite sides and "passed"
    flips with the kind as well as the side. When the price sweeps through
    the level while nothing was resting there, the venue refuses the trigger
    outright -- BingX answers 110414, "Take Profit price should be lower
    than the current price", and means it as absolute: there is no moment at
    which the order could have worked. Planning such a rung is planning a
    refusal.

    The comparison is inclusive at equality (``mark == trigger``) because a
    trigger exactly on the current price is exactly what BingX describes as
    not lower than the current price -- a resting trigger is never equal to
    the price it must rest below, or above.

    The price this is judged against is the mark, the same price the stops
    trigger against. BingX's own check may read the last price at the instant
    of arrival, so a level within a tick either way still can be refused --
    the caller owns that residual, one refusal once, and the next convergence
    re-derives what the market then allows.
    """
    downward = (side is Side.SHORT) == (kind is LegKind.TP)
    return mark <= trigger if downward else mark >= trigger


def rung_beyond_entry(side: Side, rung: Decimal, entry: Decimal | None) -> bool:
    """Is this rung a take-profit at all -- beyond the position's actual entry?

    A ladder is written against the entry the plan predicted. A fill can
    travel past it -- a limit that never met its price and is then chased at
    the market, a market order in a fast tape -- and when it does, some rung
    can end up on the *loss* side of the price the position really opened at.
    That rung is no longer a target the owner asked for: closing at the mark
    would realize the very loss its name denies, inside a trade the owner was
    told is open. It is left to the ordinary path, wherever the venue takes
    it, and the sweep is not allowed to turn a chase into an instant close.

    Crossed stops stand apart on purpose: a stop exists on the losing side,
    and a stop the market has swept through is the one order that cannot wait
    to be re-judged by anyone.
    """
    if entry is None:
        return False
    return rung < entry if side is Side.SHORT else rung > entry


def merge_colliding(targets: tuple[Decimal, ...], market: Market) -> tuple[Decimal, ...]:
    """Collapse targets that round onto the same tick.

    Two rungs at the same price are one order the venue will fill at once, and
    keeping both would mean two reduce-only legs racing for the same quantity.
    Order is preserved; the first occurrence wins.
    """
    seen: list[Decimal] = []
    for price in targets:
        if price not in seen:
            seen.append(price)
    return tuple(seen)


def ladder_prices(targets: tuple[Decimal, ...], side: Side, market: Market) -> tuple[Decimal, ...]:
    """The distinct rung prices: ordered, rounded to the tick, then merged.

    Split out so the count is answerable without building the ladder. The
    planner needs it to tell two different losses apart -- a rung that merged
    onto another's tick, and a rung that survived to the ladder and then rounded
    to no quantity -- which it was reporting as the same thing.
    """
    return merge_colliding(
        tuple(
            round_price(market, price, PriceKind.TAKE_PROFIT, side)
            for price in order_targets(targets, side)
        ),
        market,
    )


def build_ladder(
    *,
    filled_qty: Decimal,
    targets: tuple[Decimal, ...],
    shares_pct: tuple[Decimal, ...],
    side: Side,
    market: Market,
) -> tuple[TargetLeg, ...]:
    """Split the *filled* quantity across the targets.

    Sized from what actually filled, so a half-filled entry produces a half-sized
    ladder rather than reduce-only orders for a position that does not exist.

    The last rung takes the remainder rather than its own share. Flooring every
    rung would leave dust the position can never close, which is how a trade ends
    up "open" with a quantity too small to trade out of.

    **The owner's ladder decides how many rungs there are.** A signal offering
    more targets than they configured shares for is trimmed to that many: the
    surplus targets are dropped and the last configured rung takes the
    remainder, so the position still closes completely, at the target the owner
    chose to close it at.

    Before this, the extra rungs were given a filler share of one -- so a
    five-target signal against a three-rung profile closed 98% at the first
    three and left two rungs of under a percent each, sized below what most
    venues will accept. Nobody had asked for those rungs.

    Fewer targets than shares is the other direction and is unchanged: the
    shares are truncated and renormalised, so 40/35/25 becomes 53/47 on a
    two-target signal.
    """
    if filled_qty <= ZERO or not targets:
        return ()

    ordered = ladder_prices(targets, side, market)
    if shares_pct:
        ordered = ordered[: len(shares_pct)]
    shares = _shares_for(shares_pct, len(ordered))

    legs: list[TargetLeg] = []
    assigned = ZERO
    for index, (price, share) in enumerate(zip(ordered, shares, strict=True), start=1):
        if index == len(ordered):
            qty = filled_qty - assigned
        else:
            qty = round_amount(market, percent_of(filled_qty, share), RoundDir.DOWN)
        if qty <= ZERO:
            continue
        assigned += qty
        legs.append(TargetLeg(index=index, price=price, qty=qty, share_pct=share))

    if legs and assigned != filled_qty:  # pragma: no cover - the remainder covers it
        last = legs[-1]
        legs[-1] = TargetLeg(
            index=last.index,
            price=last.price,
            qty=last.qty + (filled_qty - assigned),
            share_pct=last.share_pct,
        )
    return tuple(legs)


def _shares_for(shares_pct: tuple[Decimal, ...], count: int) -> tuple[Decimal, ...]:
    """Shares for ``count`` rungs, summing to 100.

    A signal with fewer targets than the profile has shares is the case this
    handles: the shares are truncated and renormalised rather than applied to a
    ladder of a different length, which would leave the position partly open.

    The opposite case no longer reaches here -- :func:`build_ladder` trims the
    targets to the number of shares first -- so there is no padding. An empty
    ``shares_pct`` still means "split evenly", which is what a profile that has
    never had a ladder configured should do.
    """
    if count <= 0:
        return ()
    values = list(shares_pct[:count]) or [Decimal(1)] * count

    total = sum(values, ZERO)
    if total <= ZERO:
        values = [Decimal(1)] * count
        total = Decimal(count)

    head = [value / total * HUNDRED for value in values[:-1]]
    return (*head, HUNDRED - sum(head, ZERO))


# ---------------------------------------------------------------------------
# Trailing
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TrailingContext:
    """Everything a trailing rule may look at. Nothing else is available to it."""

    side: Side
    entry_price: Decimal
    current_stop: Decimal
    #: 1-based index of the target that just filled.
    tp_index: int
    #: Every target's price, in ladder order.
    target_prices: tuple[Decimal, ...]
    market: Market


@dataclass(frozen=True, slots=True)
class StopMove:
    """A proposed new stop, and the rule that proposed it."""

    new_stop: Decimal
    reason: str


def improves(side: Side, current: Decimal, proposed: Decimal) -> bool:
    """Is the proposed stop strictly better than the one we have?

    "Better" means less risk: higher for a long, lower for a short. This is the
    guard that makes a bad trailing rule harmless -- the rule may propose
    anything, and a proposal that widens the stop is simply not taken.
    """
    return proposed > current if side is Side.LONG else proposed < current


def evaluate_trailing(
    rules: list[dict[str, Any]], context: TrailingContext
) -> tuple[StopMove | None, list[str]]:
    """Apply the profile's rules to one take-profit fill.

    Returns the winning move -- the *best* one, if several rules fire -- and a
    list of complaints about rules that could not be applied. The complaints are
    returned rather than raised because a malformed rule must not stop a real
    position from being managed; it is surfaced to the owner and the trade
    carries on with the stop it has.
    """
    problems: list[str] = []
    best: StopMove | None = None

    for position, rule in enumerate(rules):
        try:
            move = _apply_rule(rule, context)
        except (KeyError, TypeError, ValueError, ArithmeticError) as exc:
            problems.append(f"rule[{position}] is not usable: {type(exc).__name__}: {exc}")
            continue
        if move is None:
            continue
        if not improves(context.side, context.current_stop, move.new_stop):
            continue
        if best is None or improves(context.side, best.new_stop, move.new_stop):
            best = move

    return best, problems


def _apply_rule(rule: dict[str, Any], context: TrailingContext) -> StopMove | None:
    """One rule. Returns ``None`` when it does not fire for this event.

    An unrecognised ``action`` raises, and :func:`evaluate_trailing` turns that
    into a reported problem. Silently ignoring it would mean a profile with a
    typo trails nothing and says nothing, which is the worst of both.
    """
    if rule.get("on") != "tp":
        return None
    if int(rule["index"]) != context.tp_index:
        return None

    minimum = rule.get("min_tp_count")
    if minimum is not None and len(context.target_prices) < int(minimum):
        # e.g. "on TP2 move the stop to TP1, but only on a 3-target signal" --
        # on a 2-target signal that would put the stop at the remaining target.
        return None

    action = str(rule["action"])
    offset_pct = Decimal(str(rule.get("offset_pct", "0")))

    if action == "sl_to_entry":
        raw = _with_offset(context.entry_price, offset_pct, context.side)
        return StopMove(new_stop=_round(raw, context), reason=f"tp{context.tp_index}:sl_to_entry")

    if action == "sl_to_tp":
        source = int(rule["tp_index"])
        if source < 1 or source > len(context.target_prices):
            raise ValueError(f"tp_index {source} is outside this signal's ladder")
        raw = _with_offset(context.target_prices[source - 1], offset_pct, context.side)
        return StopMove(
            new_stop=_round(raw, context), reason=f"tp{context.tp_index}:sl_to_tp{source}"
        )

    raise ValueError(f"unknown trailing action {action!r}")


def _with_offset(price: Decimal, offset_pct: Decimal, side: Side) -> Decimal:
    """Nudge a price in the profitable direction by a percentage.

    A positive offset on "stop to entry" means "entry plus a little", which is
    how a break-even stop stops being break-even after fees.
    """
    if offset_pct == ZERO:
        return price
    delta = percent_of(price, offset_pct)
    return price + delta if side is Side.LONG else price - delta


def _round(price: Decimal, context: TrailingContext) -> Decimal:
    """A trailed stop rounds toward safety, exactly as the original one did."""
    return round_price(context.market, price, PriceKind.STOP, context.side)
