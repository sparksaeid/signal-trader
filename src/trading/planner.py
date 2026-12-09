"""One signal in, one complete decision out -- without touching anything.

This is the seam the whole of phase 3 exists to produce. Given a signal, a
profile and a snapshot of the world, it returns either a :class:`TradePlan` --
every order that would be placed, with its exact price and quantity -- or a
:class:`~src.domain.deny.Denial` saying why not.

It is a **dry run in the literal sense**: pure, deterministic, no I/O. That has
three consequences worth stating.

* It backs ``POST /risk-profiles/{id}/simulate``. The owner can change a
  setting and see the resulting order sizes before a signal ever arrives, which
  is the difference between a risk profile you trust and one you hope about.
* Phase 5's executor calls exactly this and then places what it returns. There
  is no second sizing path, so "what the simulator showed" and "what was
  actually traded" cannot drift.
* Every branch is testable with values. The whole decision -- gates, sizing,
  ladder, margin -- is exercised without a database, an exchange, or a clock.

The order of operations is not arbitrary. The cheap categorical checks run
first; sizing only happens for a signal that has already earned it; and the
notional caps run last, because they need numbers that do not exist until the
position has been sized.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from src.config.logging import get_logger
from src.domain.brackets import (
    TargetLeg,
    build_ladder,
    ladder_prices,
    order_targets,
    validate_targets,
)
from src.domain.deny import Denial, DenyCode, TradeDeniedError
from src.domain.enums import Language, OnInsufficientMargin, Side
from src.domain.money import ZERO, Market, PriceKind, ratio_to_pct, round_price
from src.domain.risk import (
    RiskSettings,
    Sizing,
    check_margin,
    default_stop_label,
    default_target_label,
    default_target_price,
    resolve_leverage,
    resolve_stop,
    shrink_to_margin,
    size_position,
)
from src.domain.signal import SignalIntent
from src.trading.gates import GateContext, evaluate_pre_trade, evaluate_sized

log = get_logger(__name__)

#: How far the market may have run *against* a market signal before entering it
#: stops being the trade the channel described. A channel writing "MARKET :
#: 11.33" is saying where the price was; at 11.60 the stop is further away than
#: the one it drew and the first target is nearer, so the risk-to-reward is a
#: different trade. A move the other way is not a reason to refuse -- the entry
#: is simply better -- unless it has already gone through the stop.
MARKET_DRIFT_LIMIT_PCT = Decimal(2)

#: Past this, a market signal's written price is not a price the market left
#: behind -- it is a typo ("MARKET : 0.5369" for SOXS at 53.69), and refusing
#: the trade for "drift" would blame the market for a missing digit. The trade
#: is then judged by its stop and targets alone, as a market signal with no
#: written price is.
MARKET_REFERENCE_TYPO_PCT = Decimal(30)


@dataclass(frozen=True, slots=True)
class TradePlan:
    """Everything that would be placed, and the reasoning behind it."""

    symbol: str
    side: Side
    sizing: Sizing
    targets: tuple[TargetLeg, ...]
    #: Gate names that passed, in order -- the "12 of 13 checks" story.
    gates_passed: tuple[str, ...] = ()
    #: Non-fatal things the owner should still see: a rung dropped, a position
    #: shrunk to fit the margin, a target merged onto another's tick.
    warnings: tuple[str, ...] = ()

    @property
    def stop_price(self) -> Decimal:
        return self.sizing.stop_price

    @property
    def entry_count(self) -> int:
        return len(self.sizing.legs)

    def as_dict(self) -> dict[str, Any]:
        """JSON-shaped, for the API and for ``trade.risk_profile_snapshot``.

        Decimals become strings rather than floats. A plan that round-tripped
        through a JSON float would come back with a price the venue cannot
        represent, which is the whole reason this codebase has no floats in it.
        """
        return {
            "symbol": self.symbol,
            "side": self.side.value,
            "leverage": self.sizing.leverage,
            "weighted_entry": str(self.sizing.weighted_entry),
            "stop_price": str(self.sizing.stop_price),
            "stop_distance": str(self.sizing.stop_distance),
            "cost_buffer": str(self.sizing.cost_buffer),
            "qty_total": str(self.sizing.qty_total),
            "notional_usd": str(self.sizing.notional_usd),
            "margin_usd": str(self.sizing.margin_usd),
            "risk_budget_usd": str(self.sizing.risk_budget_usd),
            "projected_loss_usd": str(self.sizing.projected_loss_usd),
            "entries": [
                {"price": str(leg.price), "qty": str(leg.qty), "share_pct": str(leg.share_pct)}
                for leg in self.sizing.legs
            ],
            "targets": [
                {
                    "index": leg.index,
                    "price": str(leg.price),
                    "qty": str(leg.qty),
                    "share_pct": str(leg.share_pct),
                }
                for leg in self.targets
            ],
            "gates_passed": list(self.gates_passed),
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True, slots=True)
class PlanResult:
    """A plan, or a refusal. Never both, never neither."""

    plan: TradePlan | None = None
    denial: Denial | None = None
    gates_passed: tuple[str, ...] = field(default_factory=tuple)

    @property
    def allowed(self) -> bool:
        return self.plan is not None

    def message(self, language: Language = Language.FA) -> str:
        if self.denial is not None:
            return self.denial.message(language)
        return ""


def plan_trade(
    *,
    signal: SignalIntent,
    risk: RiskSettings,
    context: GateContext,
    market: Market,
    equity: Decimal,
    free_margin: Decimal,
    reference_price: Decimal,
    market_max_leverage: int | None = None,
) -> PlanResult:
    """Decide, completely, what this signal would do. Places nothing.

    ``reference_price`` is the current mark. It is what a missing stop is
    measured from, and it decides which rung of a ladder is dropped when one
    does not fit -- the one furthest from the market, since that is the one
    least likely to fill.
    """
    gate_result = evaluate_pre_trade(context)
    if gate_result.denial is not None:
        return PlanResult(denial=gate_result.denial, gates_passed=gate_result.passed)

    warnings: list[str] = []
    try:
        plan = _build(
            signal=signal,
            risk=risk,
            market=market,
            equity=equity,
            free_margin=free_margin,
            reference_price=reference_price,
            market_max_leverage=market_max_leverage,
            warnings=warnings,
        )
    except TradeDeniedError as denied:
        return PlanResult(denial=denied.denial, gates_passed=gate_result.passed)

    sized_result = evaluate_sized(context, plan.sizing)
    if sized_result.denial is not None:
        return PlanResult(denial=sized_result.denial, gates_passed=gate_result.passed)

    passed = (*gate_result.passed, *sized_result.passed)
    return PlanResult(
        plan=TradePlan(
            symbol=plan.symbol,
            side=plan.side,
            sizing=plan.sizing,
            targets=plan.targets,
            gates_passed=passed,
            warnings=tuple(warnings),
        ),
        gates_passed=passed,
    )


def _build(
    *,
    signal: SignalIntent,
    risk: RiskSettings,
    market: Market,
    equity: Decimal,
    free_margin: Decimal,
    reference_price: Decimal,
    market_max_leverage: int | None,
    warnings: list[str],
) -> TradePlan:
    """The sizing half. Raises :class:`TradeDeniedError` rather than returning."""
    leverage = resolve_leverage(risk, signal.leverage, market_max_leverage)
    if signal.leverage is not None and leverage != signal.leverage:
        warnings.append(f"leverage capped from {signal.leverage}x to {leverage}x")

    if signal.market_entry:
        entry_prices: tuple[Decimal, ...] = (_market_entry(signal, market, reference_price),)
    else:
        entry_prices = tuple(
            round_price(market, price, PriceKind.ENTRY, signal.side)
            for price in signal.entry_prices(risk.entry_mode)[: risk.max_entries]
        )
    if not entry_prices:
        raise TradeDeniedError(DenyCode.NO_ENTRIES)

    # A fallback stop is measured from the entry the order will fill at, not
    # from the mark: a long limit below the market with a stop 2% under the
    # mark would open beyond its own stop. The worst entry bounds every rung
    # of a ladder.
    stop_reference = min(entry_prices) if signal.side is Side.LONG else max(entry_prices)
    stop = resolve_stop(risk, signal, stop_reference, market)
    if signal.stop_loss is None:
        warnings.append(
            f"no stop in the signal; using the profile's {default_stop_label(risk, market)}"
        )
    elif not risk.use_signal_sl:
        warnings.append(
            "the profile ignores the signal's stop; "
            f"using the default {default_stop_label(risk, market)}"
        )

    sizing = size_position(
        settings=risk,
        side=signal.side,
        entry_prices=entry_prices,
        stop=stop,
        market=market,
        equity=equity,
        leverage=leverage,
        reference_price=reference_price,
    )
    for dropped in sizing.dropped_entries:
        warnings.append(f"entry {dropped} dropped: its share was below the venue minimum")

    sizing = _fit_margin(sizing, risk, free_margin, market, warnings, reference_price)

    targets = _build_targets(signal, risk, sizing, market, warnings)
    return TradePlan(symbol=signal.symbol, side=signal.side, sizing=sizing, targets=targets)


def _market_entry(signal: SignalIntent, market: Market, reference_price: Decimal) -> Decimal:
    """The price a market entry is sized at: where the market is now.

    Refused when the market has already left the trade behind: it ran past the
    channel's written price by more than :data:`MARKET_DRIFT_LIMIT_PCT` in the
    adverse direction, or it is already through the stop, so the order would
    open a position beyond its own stop.

    **A target the market already passed is not a reason to refuse the whole
    signal.** ``_build_targets`` drops those rungs and keeps the ones still
    ahead; refusing everything because TP1 was reached threw away valid TP2/TP3
    trades and was the barrier the owner asked to disable (2026-12-09).
    """
    if reference_price <= ZERO:
        # The signal may still carry a written entry; this is the venue's
        # failure to quote, and saying "no entry price" would be a lie.
        raise TradeDeniedError(DenyCode.NO_MARKET_PRICE)
    long = signal.side is Side.LONG
    market_price = f"{reference_price.normalize():f}"

    stop = signal.stop_loss
    if stop is not None and (reference_price <= stop if long else reference_price >= stop):
        raise TradeDeniedError(
            DenyCode.PRICE_MOVED, why="past_stop", market=market_price, stop=str(stop)
        )

    if signal.entries:
        written = signal.entries[0].resolve(signal.side)
        adverse = reference_price > written if long else reference_price < written
        drift = ratio_to_pct(abs(reference_price - written), written)
        typo = ratio_to_pct(abs(reference_price - written), reference_price)
        if adverse and drift > MARKET_DRIFT_LIMIT_PCT and typo <= MARKET_REFERENCE_TYPO_PCT:
            raise TradeDeniedError(
                DenyCode.PRICE_MOVED,
                why="drift",
                market=market_price,
                written=str(written),
                drift_pct=f"{drift:.2f}",
                limit_pct=str(MARKET_DRIFT_LIMIT_PCT),
            )

    return round_price(market, reference_price, PriceKind.ENTRY, signal.side)


def _fit_margin(
    sizing: Sizing,
    risk: RiskSettings,
    free_margin: Decimal,
    market: Market,
    warnings: list[str],
    reference_price: Decimal | None = None,
) -> Sizing:
    """Shrink or deny, per the profile.

    Shrinking is the default because a smaller position is still the trade the
    owner wanted, while denying means the account quietly stops trading once
    margin is committed. Either way it is recorded: a position that is not the
    size the risk profile asked for must say so.
    """
    if risk.on_insufficient_margin is OnInsufficientMargin.DENY:
        check_margin(sizing, risk, free_margin)
        return sizing

    shrunk = shrink_to_margin(sizing, risk, free_margin, market, reference_price)
    if shrunk.qty_total != sizing.qty_total:
        warnings.append(
            f"size reduced from {sizing.qty_total} to {shrunk.qty_total} to fit free margin"
        )
    return shrunk


def _build_targets(
    signal: SignalIntent,
    risk: RiskSettings,
    sizing: Sizing,
    market: Market,
    warnings: list[str],
) -> tuple[TargetLeg, ...]:
    """The take-profit ladder, or none.

    Sized here against the *planned* quantity because nothing has filled yet.
    Phase 5 re-derives it on every entry fill against what actually filled --
    which is the same function, called again with a different number.

    **Sorted, then pruned, then trimmed.** A signal offering more targets than
    the owner configured shares for is cut to that many, and "that many" has to
    mean the ones the price reaches first. This used to slice `take_profits` as
    the channel typed it, which is only the same list when the channel typed it
    in order -- and `order_targets` exists precisely because, in its own words,
    channels do occasionally list them out of order. On a channel posting
    80k/72k/75k, a two-rung profile kept 80k and 72k and laddered 72k/80k, so
    the owner's second rung sat 8,000 away instead of 3,000 and the position
    held a larger share far longer than their rules said.

    **A target the entry already passed is dropped, not fatal.** The owner
    asked for the old "market reached the first target, refuse the signal"
    barrier to be taken off (2026-12-09): it rejected a signal whose TP2/TP3
    were still ahead because TP1 was behind. The remaining targets are what
    the position aims at; when none is left, the stop is the only exit and the
    warning says so.
    """
    entry = sizing.weighted_entry
    signal_targets = signal.take_profits if risk.use_signal_tp else ()
    if signal_targets:
        ordered = order_targets(signal_targets, signal.side)
    else:
        fallback = default_target_price(risk, signal.side, entry, market)
        if fallback is None:
            warnings.append(
                (
                    "the profile ignores the signal's targets and has no default; "
                    if signal.take_profits
                    else "the signal carries no take-profit and the profile has no default; "
                )
                + "the position runs to its stop"
            )
            return ()
        ordered = (fallback,)
        warnings.append(
            (
                "the profile ignores the signal's targets; "
                if signal.take_profits
                else "no target in the signal; "
            )
            + f"using the profile's default {default_target_label(risk, market)}"
        )
    ahead = tuple(
        price for price in ordered if (price > entry if signal.side is Side.LONG else price < entry)
    )
    if len(ahead) < len(ordered):
        warnings.append(
            f"{len(ordered) - len(ahead)} target(s) already reached at the entry; dropped"
        )
    targets = ahead[: risk.tp_count]
    if not targets:
        if not ordered:
            warnings.append("the signal carries no take-profit; the position runs to its stop")
            return ()
        if not risk.enter_without_target:
            # The profile says a signal with nothing left to aim at is not a
            # trade. This is the default: the owner asked for it on 2026-12-09
            # after a fully passed ladder would have opened stop-only.
            raise TradeDeniedError(
                DenyCode.PRICE_MOVED,
                why="all_targets_passed",
                market=str(entry),
                targets=len(ordered),
            )
        warnings.append("every target is already behind the entry; the position runs to its stop")
        return ()

    validate_targets(targets, signal.side, sizing.weighted_entry, sizing.stop_price)
    legs = build_ladder(
        filled_qty=sizing.qty_total,
        targets=targets,
        shares_pct=risk.tp_shares,
        side=signal.side,
        market=market,
    )
    # Two different losses, reported as one. A rung can vanish because it
    # rounded onto another rung's tick, or because it survived to the ladder and
    # then rounded to no quantity at all -- which is a position too small to
    # split this many ways, and says something quite different to the owner.
    rungs = ladder_prices(targets, signal.side, market)
    if (merged := len(targets) - len(rungs)) > 0:
        warnings.append(f"{merged} target(s) merged onto a shared tick")
    if (undersized := len(rungs) - len(legs)) > 0:
        warnings.append(
            f"{undersized} target(s) dropped: the position is too small to split this many ways"
        )
    if sum((leg.qty for leg in legs), ZERO) != sizing.qty_total:  # pragma: no cover - invariant
        raise TradeDeniedError(
            DenyCode.TARGETS_INCONSISTENT, reason="ladder does not close the position"
        )
    return legs
