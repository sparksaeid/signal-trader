"""Position sizing. Pure ``Decimal``, no I/O, no exchange, no database.

This module exists to make one specific bug impossible.

All three reference projects sized a multi-entry signal by running the risk
calculation once **per entry**. A signal with three entries and "risk 1% per
trade" therefore risked 3%. Nobody noticed, because each individual order looked
correct and the account only drained on the days every entry filled -- which is
also the day the stop is most likely to be hit.

So the rule here is structural, not procedural: **the risk budget is consumed
once, for the aggregate position.** The size is computed from the *weighted
average* entry against the stop, and then split across the entries. There is no
code path that computes a size per entry, so there is nothing to forget.

The arithmetic
--------------

With weighted entry ``E``, stop ``S``, contract size ``c``, taker fee ``f`` and
slippage ``σ``::

    w_i         = allocation_i / Σ allocation
    E           = Σ w_i · E_i
    d           = |E − S|                              ; d ≤ 0 → deny
    cost_buffer = E · (2f + σ)                         ; entry fee + exit fee + slip
    qty_total   = R / ((d + cost_buffer) · c)          ← ONCE, off the average
    qty_i       = floor_to_step(qty_total · w_i)       ; remainder → the last leg

``cost_buffer`` is why a "1% risk" trade loses slightly less than 1% and never
more: the fees to get in and out, and the slippage on the stop, are budgeted
*before* sizing rather than discovered afterwards. Two fees, because a stopped
trade pays on the way in and on the way out.

The permanent regression test for all of this is in
``tests/unit/test_risk_sizing.py``: a three-entry signal and its single-entry
equivalent at ``E`` must produce the same total risk.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal

from src.domain.deny import DenyCode, TradeDeniedError
from src.domain.enums import (
    EntryMode,
    InstrumentKind,
    LeverageMode,
    OnInsufficientMargin,
    RiskMode,
    Side,
    VenueKind,
)
from src.domain.money import (
    HUNDRED,
    ZERO,
    Market,
    PriceKind,
    RoundDir,
    bps_of,
    notional,
    percent_of,
    ratio_to_pct,
    round_amount,
    round_price,
)
from src.domain.signal import SignalIntent

#: What a venue charges a taker, in basis points, when nothing better is known.
#: BingX is 5 bps on USDT-M perpetuals. Phase 5 reads the real number off the
#: market; until then this is deliberately not optimistic.
DEFAULT_TAKER_FEE_BPS = Decimal(5)

#: A retail MT5 account pays the spread in the quoted price, not five basis
#: points a side, and 20 bps of slippage is a crypto default that swamps a
#: five-pip forex stop. Commission is about 0.3 bps a side on a standard
#: account; half a basis point of slippage is a conservative allowance. The old
#: 4 bps total was 4.3 *pips* on EURUSD and turned a 1.8-pip stop into a
#: six-pip loss, denying a valid signal on a $97 demo (2026-12-08).
MT5_TAKER_FEE_BPS = Decimal("0.3")
MT5_SLIPPAGE_BPS = Decimal("0.5")


def with_venue_costs(settings: RiskSettings, venue: VenueKind) -> RiskSettings:
    """The cost buffer the venue actually charges.

    Crypto perps keep the profile's taker fee and slippage. A broker's spread is
    already in the price, so the buffer is a small commission/slippage allowance;
    using the crypto numbers here inflates every stop and makes small accounts
    fail the minimum-lot check for no real reason.
    """
    if venue is VenueKind.MT5:
        return replace(settings, taker_fee_bps=MT5_TAKER_FEE_BPS, slippage_bps=MT5_SLIPPAGE_BPS)
    return settings


@dataclass(frozen=True, slots=True)
class RiskSettings:
    """The part of a ``RiskProfile`` that sizing actually needs.

    A separate value object rather than the ORM row, so this module never
    imports the database and a test can express a scenario in six lines. Phase 5
    builds one of these from the profile and snapshots it onto the trade.
    """

    risk_mode: RiskMode = RiskMode.PERCENT_BALANCE
    risk_value: Decimal = Decimal(1)
    #: Ceiling on implied risk, enforced even in the modes that size by notional.
    max_risk_pct: Decimal = Decimal(3)
    max_sl_distance_pct: Decimal = Decimal(10)
    #: Used when the signal carries no stop and the profile allows a fallback.
    #: Crypto venues use the percent; a broker uses ``default_sl_pips`` and the
    #: symbol's own pip size.
    default_sl_pct: Decimal = Decimal(2)
    use_signal_sl: bool = True

    entry_mode: EntryMode = EntryMode.FIRST_ONLY
    max_entries: int = 3
    entry_allocation: tuple[Decimal, ...] = (Decimal(50), Decimal(30), Decimal(20))

    tp_count: int = 3
    #: Percentage of the filled position closed at each target. The database
    #: CHECKs that these sum to 100; the ladder renormalises anyway, because the
    #: signal may carry a different number of targets than the profile expects.
    tp_shares: tuple[Decimal, ...] = (Decimal(50), Decimal(30), Decimal(20))
    use_signal_tp: bool = True
    #: Fallback target distance when the signal carries none. Crypto uses the
    #: percentage; a broker uses the pip distance and its symbol's pip size.
    default_tp_pct: Decimal = Decimal(3)
    default_sl_pips: Decimal = Decimal(20)
    default_tp_pips: Decimal = Decimal(40)
    #: When the price has already passed every target, refuse the signal rather
    #: than open it stop-only. Off by default; the profile can opt in.
    enter_without_target: bool = False

    leverage_mode: LeverageMode = LeverageMode.FROM_SIGNAL_CAPPED
    leverage: int = 5
    max_leverage: int = 20

    taker_fee_bps: Decimal = DEFAULT_TAKER_FEE_BPS
    slippage_bps: Decimal = Decimal(20)
    max_margin_utilization_pct: Decimal = Decimal(50)
    #: Shrink to what the margin allows, or refuse. Shrinking is the default: a
    #: smaller position is still the trade the owner wanted, while refusing
    #: means the account quietly stops trading once margin is committed.
    on_insufficient_margin: OnInsufficientMargin = OnInsufficientMargin.SHRINK


@dataclass(frozen=True, slots=True)
class EntryLeg:
    """One entry order: where, how much, and what share of the whole it is."""

    price: Decimal
    qty: Decimal
    share_pct: Decimal


@dataclass(frozen=True, slots=True)
class Sizing:
    """The answer, with every number that went into it.

    Everything here is kept rather than recomputed downstream, because the Mini
    App's dry-run screen and the trade's stored snapshot both need to show the
    owner *why* the size is what it is -- and a number re-derived later from
    rounded inputs will not match.
    """

    side: Side
    weighted_entry: Decimal
    stop_price: Decimal
    stop_distance: Decimal
    cost_buffer: Decimal
    qty_total: Decimal
    legs: tuple[EntryLeg, ...]
    leverage: int
    notional_usd: Decimal
    margin_usd: Decimal
    #: Risk asked for, and risk actually taken once quantities were rounded down.
    risk_budget_usd: Decimal
    projected_loss_usd: Decimal
    #: Entries dropped because their share fell below the venue's minimum.
    dropped_entries: tuple[Decimal, ...] = ()

    @property
    def risk_pct_of(self) -> Decimal:
        """Realised risk as a percentage of the budget. Never above 100."""
        return ratio_to_pct(self.projected_loss_usd, self.risk_budget_usd)


# ---------------------------------------------------------------------------
# Leverage
# ---------------------------------------------------------------------------


def resolve_leverage(
    settings: RiskSettings, signal_leverage: int | None, market_max: int | None = None
) -> int:
    """What leverage to actually use.

    The venue's own ceiling is applied last and unconditionally. A profile that
    permits 50x on a market that allows 20 is a profile that would have every
    order rejected, and finding that out at order time is a wasted round trip on
    every single signal.
    """
    if settings.leverage_mode is LeverageMode.FIXED or signal_leverage is None:
        chosen = settings.leverage
    elif settings.leverage_mode is LeverageMode.FROM_SIGNAL:
        chosen = signal_leverage
    else:
        chosen = min(signal_leverage, settings.max_leverage)

    chosen = min(chosen, settings.max_leverage)
    if market_max is not None:
        chosen = min(chosen, market_max)
    return max(1, chosen)


# ---------------------------------------------------------------------------
# The stop
# ---------------------------------------------------------------------------


def resolve_stop(
    settings: RiskSettings, signal: SignalIntent, reference_price: Decimal, market: Market
) -> Decimal:
    """The stop we will actually place, rounded toward safety.

    Falls back to the profile's percentage only when the profile says to. A
    signal without a stop is not an invitation to invent one quietly -- with
    ``use_signal_sl`` off, or with no stop at all, the fallback is explicit and
    visible in the plan.
    """
    raw = signal.stop_loss if (settings.use_signal_sl and signal.stop_loss) else None
    if raw is None:
        distance = default_stop_distance(settings, reference_price, market)
        raw = reference_price - distance if signal.side is Side.LONG else reference_price + distance

    stop = round_price(market, raw, PriceKind.STOP, signal.side)
    if stop <= ZERO:
        raise TradeDeniedError(DenyCode.INVALID_STOP, stop=str(stop))
    return stop


def _broker_pip(market: Market) -> Decimal | None:
    """The symbol's pip, or None on a crypto venue.

    A crypto venue has no stable pip; a broker does, and ``SymbolSpec.pip_size``
    is the terminal's own answer -- 0.0001 on a five-digit EURUSD, 0.01 on gold.
    ``Market`` is a protocol, so the fields are read defensively.
    """
    if getattr(market, "instrument_kind", InstrumentKind.CRYPTO_PERP) is InstrumentKind.CRYPTO_PERP:
        return None
    return getattr(market, "pip_size", None) or market.tick_size


def default_stop_distance(
    settings: RiskSettings, reference_price: Decimal, market: Market
) -> Decimal:
    """The fallback stop, in the unit the venue actually speaks."""
    pip = _broker_pip(market)
    if pip is not None and settings.default_sl_pips > ZERO:
        return settings.default_sl_pips * pip
    return percent_of(reference_price, settings.default_sl_pct)


def default_stop_label(settings: RiskSettings, market: Market) -> str:
    """How the fallback stop reads in a warning, in the venue's unit."""
    if _broker_pip(market) is not None and settings.default_sl_pips > ZERO:
        return f"{settings.default_sl_pips.normalize():f} pips"
    return f"{settings.default_sl_pct.normalize():f}%"


def default_target_price(
    settings: RiskSettings, side: Side, entry: Decimal, market: Market
) -> Decimal | None:
    """The fallback take-profit, or ``None`` when the profile has no default.

    One rung, on the profitable side of the entry, in the same venue-aware unit
    as the stop. The caller decides whether it is placed and how it is split;
    this only answers "where".
    """
    pip = _broker_pip(market)
    if pip is not None and settings.default_tp_pips > ZERO:
        distance = settings.default_tp_pips * pip
    elif settings.default_tp_pct > ZERO:
        distance = percent_of(entry, settings.default_tp_pct)
    else:
        return None
    raw = entry + distance if side is Side.LONG else entry - distance
    target = round_price(market, raw, PriceKind.TAKE_PROFIT, side)
    if target <= ZERO or target == entry:
        return None
    return target


def default_target_label(settings: RiskSettings, market: Market) -> str:
    if _broker_pip(market) is not None and settings.default_tp_pips > ZERO:
        return f"{settings.default_tp_pips.normalize():f} pips"
    return f"{settings.default_tp_pct.normalize():f}%"


def validate_stop(
    settings: RiskSettings, side: Side, entry: Decimal, stop: Decimal, market: Market
) -> Decimal:
    """Check the stop is on the correct side and a sane distance. Returns ``d``.

    A stop on the wrong side of the entry is the parse error that costs the most:
    it produces a "stop" that is really a take-profit, so the position closes for
    a loss the moment it is opened.
    """
    if side is Side.LONG and stop >= entry:
        raise TradeDeniedError(
            DenyCode.INVALID_STOP, entry=str(entry), stop=str(stop), side=side.value
        )
    if side is Side.SHORT and stop <= entry:
        raise TradeDeniedError(
            DenyCode.INVALID_STOP, entry=str(entry), stop=str(stop), side=side.value
        )

    distance = abs(entry - stop)
    if distance < market.tick_size:
        raise TradeDeniedError(
            DenyCode.STOP_TOO_TIGHT, distance=str(distance), tick=str(market.tick_size)
        )

    distance_pct = ratio_to_pct(distance, entry)
    if distance_pct > settings.max_sl_distance_pct:
        raise TradeDeniedError(
            DenyCode.STOP_TOO_WIDE,
            distance_pct=f"{distance_pct:.3f}",
            limit_pct=str(settings.max_sl_distance_pct),
        )
    return distance


# ---------------------------------------------------------------------------
# Sizing
# ---------------------------------------------------------------------------


def weights_for(allocation: tuple[Decimal, ...], count: int) -> tuple[Decimal, ...]:
    """Normalised weights for ``count`` entries, summing to exactly 1.

    The profile's allocation may be longer than the entries the signal gave, so
    it is truncated and renormalised. The last weight is computed as the
    remainder rather than divided, so the sum is exactly 1 and the quantities
    below cannot drift a step away from the total.
    """
    if count <= 0:
        raise TradeDeniedError(DenyCode.NO_ENTRIES)
    shares = list(allocation[:count]) or [Decimal(1)] * count
    while len(shares) < count:
        shares.append(Decimal(1))

    total = sum(shares, ZERO)
    if total <= ZERO:
        shares = [Decimal(1)] * count
        total = Decimal(count)

    weights = [share / total for share in shares[:-1]]
    weights.append(Decimal(1) - sum(weights, ZERO))
    return tuple(weights)


def weighted_entry_price(prices: tuple[Decimal, ...], weights: tuple[Decimal, ...]) -> Decimal:
    return sum((price * weight for price, weight in zip(prices, weights, strict=True)), ZERO)


def cost_buffer_for(entry: Decimal, settings: RiskSettings) -> Decimal:
    """Fees in, fees out, and slippage -- budgeted before sizing, not after.

    Two taker fees because a trade that reaches its stop paid to get in and pays
    to get out. Leaving this out is not a rounding error: at 5 bps a side plus 20
    bps of slippage on a 1% stop, it is about 3% of the risk budget, every trade,
    always in the same direction.
    """
    return bps_of(entry, settings.taker_fee_bps * 2 + settings.slippage_bps)


def split_quantity(
    total: Decimal, weights: tuple[Decimal, ...], market: Market
) -> tuple[Decimal, ...]:
    """Split a total onto the venue's step grid without ever exceeding it.

    Every leg but the last is floored; the last takes the remainder. Flooring all
    of them would leave a dust remainder unspent, and rounding any of them up
    would spend more than the risk budget allowed -- which is the direction that
    matters.
    """
    if len(weights) == 1:
        return (total,)

    head = [round_amount(market, total * weight, RoundDir.DOWN) for weight in weights[:-1]]
    tail = total - sum(head, ZERO)
    legs = (*head, tail)
    assert sum(legs, ZERO) <= total, "a split must never exceed the total it came from"
    return legs


def size_position(
    *,
    settings: RiskSettings,
    side: Side,
    entry_prices: tuple[Decimal, ...],
    stop: Decimal,
    market: Market,
    equity: Decimal,
    leverage: int,
    reference_price: Decimal | None = None,
) -> Sizing:
    """Size one position. The risk budget is spent once, on the whole thing.

    ``entry_prices`` may be dropped from -- if a leg's share lands below what the
    venue will accept, an entry is removed, the remaining allocations are
    renormalised, and the whole thing is sized again. Only when a single entry
    still fails is the trade denied, because "the ladder does not fit" and "the
    trade does not fit" are different answers.

    ``reference_price`` is the current mark, and it decides *which* entry goes:
    the one furthest from the market, because that is the rung least likely to
    fill. Without it the last entry is dropped, since channels list their
    entries nearest-first. Dropping by distance from the weighted average would
    be the obvious-looking choice and is wrong -- on a falling ladder the
    average sits in the middle, so the rung nearest the market can be the
    furthest from it, and that is the one most likely to actually trade.
    """
    if not entry_prices:
        raise TradeDeniedError(DenyCode.NO_ENTRIES)
    if equity <= ZERO:
        raise TradeDeniedError(DenyCode.NO_BALANCE, equity=str(equity))

    prices = tuple(entry_prices)
    dropped: list[Decimal] = []

    while True:
        weights = weights_for(settings.entry_allocation, len(prices))
        entry = weighted_entry_price(prices, weights)
        distance = validate_stop(settings, side, entry, stop, market)
        buffer = cost_buffer_for(entry, settings)

        budget, qty_total = _budget_and_quantity(
            settings=settings,
            entry=entry,
            distance=distance,
            buffer=buffer,
            market=market,
            equity=equity,
            leverage=leverage,
        )

        legs_qty = split_quantity(qty_total, weights, market)
        floor = _minimum_amount(market, entry)

        undersized = [i for i, qty in enumerate(legs_qty) if qty < floor]
        if undersized and len(prices) > 1:
            index = _furthest_from_market(prices, reference_price)
            dropped.append(prices[index])
            prices = tuple(p for i, p in enumerate(prices) if i != index)
            continue

        if qty_total < floor:
            raise TradeDeniedError(
                DenyCode.BELOW_MIN_NOTIONAL,
                qty=str(qty_total),
                minimum=str(floor),
                notional=f"{notional(market, entry, qty_total):.4f}",
                # The two numbers that turn "below minimum" into a decision:
                # what the smallest order would risk, and what the owner asked
                # to risk. On a small account the first can exceed the second
                # by an order of magnitude, and no setting can close that gap.
                min_risk_usd=f"{_risk_per_unit(market, distance, buffer) * floor:.2f}",
                risk_budget_usd=f"{budget:.2f}",
                equity=f"{equity:.2f}",
            )
        if market.max_qty is not None and qty_total > market.max_qty:
            raise TradeDeniedError(
                DenyCode.ABOVE_MAX_QTY, qty=str(qty_total), maximum=str(market.max_qty)
            )

        return _assemble(
            settings=settings,
            side=side,
            prices=prices,
            weights=weights,
            legs_qty=legs_qty,
            entry=entry,
            stop=stop,
            distance=distance,
            buffer=buffer,
            qty_total=qty_total,
            budget=budget,
            leverage=leverage,
            market=market,
            equity=equity,
            dropped=tuple(dropped),
        )


def _furthest_from_market(prices: tuple[Decimal, ...], reference: Decimal | None) -> int:
    """Which rung to give up on: the one least likely to ever fill."""
    if reference is None:
        # Channels list entries nearest-first, so the tail is the far end.
        return len(prices) - 1
    return max(range(len(prices)), key=lambda i: abs(prices[i] - reference))


def _minimum_amount(market: Market, price: Decimal) -> Decimal:
    """The smallest size the venue accepts here, from *both* of its floors.

    ``min_qty`` and ``min_notional`` are independent, and which one binds depends
    on the price. On BingX BTC the notional floor is 2 USDT but the quantity
    floor of 0.0001 BTC is worth about 7 -- so checking only the notional, as the
    reference did, is wrong on most symbols.
    """
    floors = [market.min_qty or ZERO]
    if market.min_notional and price > ZERO:
        floors.append(market.min_notional / (price * market.contract_size))
    return round_amount(market, max(floors), RoundDir.UP)


def _risk_per_unit(market: Market, distance: Decimal, buffer: Decimal) -> Decimal:
    """Loss on one unit of quantity if the stop is hit.

    Crypto perps price one contract in base units, so the loss is the distance
    times the contract multiplier. MT5 prices lots against a per-tick value the
    broker reports in the account currency, so the same distance becomes::

        ticks * tick_value

    Using the crypto formula on a forex symbol would be wrong by the contract
    size (100,000 on a standard lot), which is the sort of error that looks like
    a plausible position until the stop fills.
    """
    instrument = getattr(market, "instrument_kind", InstrumentKind.CRYPTO_PERP)
    tick_value = getattr(market, "tick_value", None)
    if (
        instrument is not InstrumentKind.CRYPTO_PERP
        and tick_value is not None
        and market.tick_size > ZERO
    ):
        return ((distance + buffer) / market.tick_size) * tick_value
    return (distance + buffer) * market.contract_size


def _budget_and_quantity(
    *,
    settings: RiskSettings,
    entry: Decimal,
    distance: Decimal,
    buffer: Decimal,
    market: Market,
    equity: Decimal,
    leverage: int,
) -> tuple[Decimal, Decimal]:
    """The risk budget and the total quantity, per sizing mode.

    Two shapes live here. ``FIXED_USD`` and ``PERCENT_BALANCE`` are true
    risk-per-trade modes: the budget is the input and the size follows from the
    stop distance. ``FIXED_QTY`` and ``FIXED_MARGIN`` size by notional and have
    their implied risk checked afterwards -- which is the correct place for that
    check, because sizing by notional while ignoring the stop is precisely the
    defect this project exists not to repeat.
    """
    per_unit = _risk_per_unit(market, distance, buffer)
    if per_unit <= ZERO:
        # A zero tick value is a symbol-spec problem, not a wrong-side stop.
        # The live MT5 XAUUSD reported 0 and every sizing attempt was labelled
        # invalid_stop; the owner was told the stop was on the wrong side.
        raise TradeDeniedError(
            DenyCode.TICK_VALUE_MISSING,
            symbol=getattr(market, "symbol", ""),
            distance=str(distance),
        )

    if settings.risk_mode is RiskMode.FIXED_USD:
        budget = settings.risk_value
        return budget, round_amount(market, budget / per_unit, RoundDir.DOWN)

    if settings.risk_mode is RiskMode.PERCENT_BALANCE:
        budget = percent_of(equity, settings.risk_value)
        return budget, round_amount(market, budget / per_unit, RoundDir.DOWN)

    if settings.risk_mode is RiskMode.FIXED_QTY:
        qty = round_amount(market, settings.risk_value, RoundDir.DOWN)
        return qty * per_unit, qty

    # FIXED_MARGIN: the owner names the margin, leverage turns it into notional.
    target_notional = settings.risk_value * Decimal(leverage)
    qty = round_amount(market, target_notional / (entry * market.contract_size), RoundDir.DOWN)
    return qty * per_unit, qty


def _assemble(
    *,
    settings: RiskSettings,
    side: Side,
    prices: tuple[Decimal, ...],
    weights: tuple[Decimal, ...],
    legs_qty: tuple[Decimal, ...],
    entry: Decimal,
    stop: Decimal,
    distance: Decimal,
    buffer: Decimal,
    qty_total: Decimal,
    budget: Decimal,
    leverage: int,
    market: Market,
    equity: Decimal,
    dropped: tuple[Decimal, ...],
) -> Sizing:
    position_notional = notional(market, entry, qty_total)
    margin = position_notional / Decimal(leverage)
    projected_loss = _risk_per_unit(market, distance, buffer) * qty_total

    implied_risk_pct = ratio_to_pct(projected_loss, equity)
    if implied_risk_pct > settings.max_risk_pct:
        raise TradeDeniedError(
            DenyCode.RISK_EXCEEDED,
            risk_pct=f"{implied_risk_pct:.3f}",
            limit_pct=str(settings.max_risk_pct),
            loss_usd=f"{projected_loss:.2f}",
        )

    legs = tuple(
        EntryLeg(price=price, qty=qty, share_pct=weight * HUNDRED)
        for price, qty, weight in zip(prices, legs_qty, weights, strict=True)
    )
    return Sizing(
        side=side,
        weighted_entry=entry,
        stop_price=stop,
        stop_distance=distance,
        cost_buffer=buffer,
        qty_total=qty_total,
        legs=legs,
        leverage=leverage,
        notional_usd=position_notional,
        margin_usd=margin,
        risk_budget_usd=budget,
        projected_loss_usd=projected_loss,
        dropped_entries=dropped,
    )


def check_margin(sizing: Sizing, settings: RiskSettings, free_margin: Decimal) -> None:
    """Refuse a trade the account cannot actually afford to open.

    ``max_margin_utilization_pct`` is the interesting half: even with the margin
    available, one trade taking most of the free balance leaves nothing for the
    next signal, and a system that fans one signal out to several accounts is
    exactly the kind that discovers this at the worst moment.
    """
    allowed = percent_of(free_margin, settings.max_margin_utilization_pct)
    if sizing.margin_usd > free_margin:
        raise TradeDeniedError(
            DenyCode.INSUFFICIENT_MARGIN,
            required=f"{sizing.margin_usd:.2f}",
            free=f"{free_margin:.2f}",
        )
    if sizing.margin_usd > allowed:
        raise TradeDeniedError(
            DenyCode.INSUFFICIENT_MARGIN,
            required=f"{sizing.margin_usd:.2f}",
            allowed=f"{allowed:.2f}",
            utilization_cap_pct=str(settings.max_margin_utilization_pct),
        )


def shrink_to_margin(
    sizing: Sizing,
    settings: RiskSettings,
    free_margin: Decimal,
    market: Market,
    reference_price: Decimal | None = None,
) -> Sizing:
    """Re-size down to what the free margin allows, keeping the split intact.

    The alternative -- denying -- is also valid and is what
    ``on_insufficient_margin='deny'`` selects. Shrinking is the default because a
    smaller position is still the trade the owner wanted, while a denial on a
    busy day means the account quietly stops trading once margin is committed.

    **A smaller total has to be split across fewer rungs, not the same number of
    smaller ones.** :func:`size_position` already knows this -- it drops the rung
    furthest from the market and re-splits until every leg clears the venue
    floor -- and this function did not. It checked only that the *total* cleared
    the floor and then divided it by the original weights, so a three-entry
    ladder squeezed hard enough came back as ``0.0001 / 0 / 0.0002``: a
    zero-quantity order the venue refuses, on a signal that had passed every
    gate. The floor is per leg because the venue's minimum is per order.

    ``reference_price`` decides which rung goes, exactly as it does in
    :func:`size_position`: the one furthest from the market, since that is the
    one least likely to fill. Without it the last is dropped, channels listing
    their entries nearest-first.
    """
    allowed = percent_of(free_margin, settings.max_margin_utilization_pct)
    if sizing.margin_usd <= allowed:
        return sizing

    scale = allowed / sizing.margin_usd if sizing.margin_usd > ZERO else ZERO
    qty_total = round_amount(market, sizing.qty_total * scale, RoundDir.DOWN)
    floor = _minimum_amount(market, sizing.weighted_entry)
    if qty_total < floor:
        raise TradeDeniedError(
            DenyCode.INSUFFICIENT_MARGIN,
            required=f"{sizing.margin_usd:.2f}",
            allowed=f"{allowed:.2f}",
            shrunk_to=str(qty_total),
            minimum=str(floor),
        )

    legs = sizing.legs
    dropped = list(sizing.dropped_entries)
    while True:
        # Renormalised each time round: after a drop the surviving shares no
        # longer sum to 100, and weights that do not sum to one would spend less
        # than the margin allowed.
        weights = weights_for(tuple(leg.share_pct for leg in legs), len(legs))
        legs_qty = split_quantity(qty_total, weights, market)
        if len(legs) == 1 or all(qty >= floor for qty in legs_qty):
            break
        index = _furthest_from_market(tuple(leg.price for leg in legs), reference_price)
        dropped.append(legs[index].price)
        legs = tuple(leg for i, leg in enumerate(legs) if i != index)

    per_unit = _risk_per_unit(market, sizing.stop_distance, sizing.cost_buffer)
    return Sizing(
        side=sizing.side,
        weighted_entry=sizing.weighted_entry,
        stop_price=sizing.stop_price,
        stop_distance=sizing.stop_distance,
        cost_buffer=sizing.cost_buffer,
        qty_total=qty_total,
        legs=tuple(
            EntryLeg(price=leg.price, qty=qty, share_pct=weight * HUNDRED)
            for leg, qty, weight in zip(legs, legs_qty, weights, strict=True)
        ),
        leverage=sizing.leverage,
        notional_usd=notional(market, sizing.weighted_entry, qty_total),
        margin_usd=notional(market, sizing.weighted_entry, qty_total) / Decimal(sizing.leverage),
        risk_budget_usd=sizing.risk_budget_usd,
        projected_loss_usd=per_unit * qty_total,
        dropped_entries=tuple(dropped),
    )
