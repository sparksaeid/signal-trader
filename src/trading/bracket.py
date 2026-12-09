"""Keeping a live position's protective orders equal to what it actually holds.

One function does the work -- :meth:`BracketManager.sync` -- and it is written
as a *convergence* rather than as a sequence of steps. It reads what the
position is, computes what its protective orders ought to be, and issues only
the difference. That makes it safe to call from four different places (an entry
fill, a take-profit fill, the reconciler, the protection watchdog) and safe to
call twice, which matters because all four of those will sometimes happen at
once.

The three rules it exists to enforce:

**Sized from what filled, never from what was planned.** The Binance reference
computes its take-profit quantities from the intended position size and never
revisits them, so a limit entry that fills 30% leaves reduce-only orders for a
position that does not exist -- and, worse, places brackets only when the entry
reports ``closed``, so that 30% gets no stop and no target at all, indefinitely.
Here the ladder is derived from ``trade.remaining_qty`` every single time.

**A rung too small to place is folded into the next one, not sent and rejected.**
Two venue floors apply -- a minimum quantity and a minimum notional -- and the
binding one is whichever is larger. A three-rung ladder on a small position
routinely produces a first rung below both. The MT reference refuses the whole
signal in that case, which is defensible for a broker where nothing has filled
yet; here the position is already open, so refusing is not available and
silently sending a doomed order is worse than merging.

**Over-protection is safe; under-protection is not.** Every protective order in
this system is reduce-only by construction, so two stops on one position close
it once and the second becomes a no-op. That is what lets the stop attached to
the entry order stay where it is while a standalone stop we own by client order
id is placed alongside it: the attached one gives a naked window of zero, and
the one we own is the one trailing can move. A trailed stop is always nearer the
market than the stop it replaced, so it always triggers first and the older one
never fires.

**A rung the market has already crossed is taken at the market, not retried.**
The convergence used to plan purely from the trade's rows, and the venue only
accepts a trigger resting on the far side of the current price: a take-profit
the price has run past can never be placed, and re-sending it on every sweep
fails for ever -- BingX refused trade 568's ``tp1@8.034`` with code 110414
roughly three hundred and fifty times, one Telegram alert each, while the
position sat somewhere between that rung and the next. So the convergence reads
the mark price when it has legs to send, and a level the price is already
through is closed at the market instead -- which books the rung at a price at
least as good as its target, same reduce-only discipline, same fill machinery.

With one gate: the entry. A crossed rung counts as a target the market is
handing over only when the rung is beyond the position's *actual* fill in the
profitable direction. A fill can travel past the plan -- an expiry chase, a
market order in a fast tape -- and leave a rung on the loss side of what was
really opened; taking that would close, in one sweep and at a loss, a trade
the owner chose to open. Those rungs stay on the ordinary path, whatever the
venue says. A crossed stop keeps no gate: a stop's purpose is the losing side,
and a swept stop is the one order that cannot wait. When the plan is behind
the market, the market wins -- but only where the plan still means something.

Nothing here cancels an order this system did not place. An operator who put a
manual stop on the venue meant it.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from src.config.logging import get_logger
from src.db.models.trade import PositionLeg, Trade
from src.db.uow import UnitOfWorkFactory
from src.domain.brackets import TargetLeg, build_ladder, rung_beyond_entry, trigger_passed
from src.domain.enums import (
    LegKind,
    LegStatus,
    NotificationKind,
    OrderPurpose,
    OrderStatus,
    OrderType,
    Side,
)
from src.domain.money import ZERO
from src.exchanges.errors import AmbiguousResultError, ExchangeError, PositionGoneError
from src.exchanges.models import OrderSnapshot, PositionSnapshot, SymbolSpec
from src.exchanges.port import (
    BracketRequest,
    ExchangeAdapter,
    ProtectiveRequest,
    trade_id_of,
)
from src.runtime.adapters import AdapterPool
from src.runtime.lifecycle import Lifecycle
from src.runtime.locks import KeyedLocks, trade_key
from src.trading.entries import closing_order_side
from src.trading.fills import refresh
from src.trading.orders import (
    OrderFact,
    apply_ack,
    live,
    mark_status,
    new_order_row,
    sent,
    total_amount,
    verify_ack,
)

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class DesiredLeg:
    """One protective order the position ought to have right now."""

    kind: LegKind
    #: 1-based within its kind; matches ``position_leg.leg_index``.
    index: int
    price: Decimal
    qty: Decimal
    position_leg_id: int | None = None

    @property
    def purpose(self) -> OrderPurpose:
        return OrderPurpose.SL if self.kind is LegKind.SL else OrderPurpose.TP


@dataclass(frozen=True, slots=True)
class TradeFacts:
    """The trade, read out into values inside the transaction that loaded it.

    Same reasoning as :class:`~src.trading.orders.OrderFact`: a row that
    outlives its unit of work has either been expired by the rollback or is
    quietly reloading from a later state, and the convergence below spans
    four transactions and two network calls.
    """

    id: int
    exchange_account_id: int
    symbol: str
    side: Side
    filled_qty: Decimal
    closed_qty: Decimal
    sl_price: Decimal | None
    sl_confirmed: bool
    correlation_id: str | None
    #: What the position actually opened at. The plan's rungs are judged
    #: against it, not against the plan's own entry: a fill can travel past
    #: the planned price (a chased limit, a fast tape), and a rung it left on
    #: the wrong side is no longer a target the owner asked for.
    avg_entry_price: Decimal | None

    @classmethod
    def of(cls, trade: Trade) -> TradeFacts:
        return cls(
            id=int(trade.id),
            exchange_account_id=int(trade.exchange_account_id),
            symbol=trade.symbol,
            side=trade.side,
            filled_qty=trade.filled_qty,
            closed_qty=trade.closed_qty,
            sl_price=trade.sl_price,
            sl_confirmed=trade.sl_confirmed,
            correlation_id=trade.correlation_id,
            avg_entry_price=trade.avg_entry_price,
        )

    @property
    def remaining_qty(self) -> Decimal:
        return self.filled_qty - self.closed_qty


@dataclass(slots=True)
class SyncReport:
    """What one convergence did, in terms an operator can read."""

    trade_id: int
    placed: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    already_correct: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    #: Legs the venue refused because the position had already closed there.
    #: Kept out of ``failed``: they are the reconciler's news, not an alarm.
    position_gone: list[str] = field(default_factory=list)
    #: Rungs the market had already crossed before this sync could rest them.
    #: Each was closed at the market price instead of left to fail one trigger
    #: at a time, and the fill machinery tells the owner from there. News in
    #: the same register as a filled rung, never a failure.
    taken: list[str] = field(default_factory=list)
    #: True when a stop covering the whole remaining position is live and known.
    protected: bool = False

    @property
    def changed(self) -> bool:
        return bool(self.placed or self.replaced or self.taken)


class BracketManager:
    """The protective half of a trade, kept equal to the position it protects."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        adapters: AdapterPool,
        *,
        lifecycle: Lifecycle | None = None,
        locks: KeyedLocks | None = None,
    ) -> None:
        self._uow = uow_factory
        self._adapters = adapters
        self._lifecycle = lifecycle or Lifecycle()
        # `is not None`, not `or`: KeyedLocks defines __len__, so an empty one is
        # falsy and `locks or KeyedLocks()` silently discarded the shared table
        # every caller passes -- see the note in runtime/locks.py.
        self._locks = locks if locks is not None else KeyedLocks()

    # ------------------------------------------------------------------ api

    async def sync(self, trade_id: int) -> SyncReport:
        """Make this trade's protective orders match the position it holds.

        Idempotent. Called on every fill, by the reconciler, and by the
        watchdog; two of those arriving together is normal and costs one
        wasted read.
        """
        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:
                return SyncReport(trade_id=trade_id, notes=["no such trade"])
            account_id, symbol = int(trade.exchange_account_id), trade.symbol

        adapter = self._adapters.find(account_id)
        if adapter is None:
            return SyncReport(trade_id=trade_id, notes=["the account has no started adapter"])

        if not adapter.capabilities.multi_target_positions:
            # The entry carried the stop and the last take-profit the broker can
            # hold. Earlier rungs are taken at market by TargetManager; there is
            # no separate ladder to place here -- but the stop and the attached
            # target still move when trailing or the owner says so.
            async with self._locks.hold(trade_key(account_id, symbol)):
                return await self._sync_one_tp(trade_id, adapter)

        async with self._locks.hold(trade_key(account_id, symbol)):
            return await self._sync_locked(trade_id, adapter)

    async def _sync_one_tp(self, trade_id: int, adapter: ExchangeAdapter) -> SyncReport:
        """Keep the stop and the one attached target equal to the trade's rows.

        A venue with one TP per position (MT5) carries its protection as
        properties of the position, not as orders. The bracket used to return
        here with "protected" and never touch them, so a trailing rule or the
        owner's stop move changed the trade row and not the venue (trade 62,
        2026-12-09: the row said 1.08661, the position still 1.08770).
        """
        report = SyncReport(trade_id=trade_id)
        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:
                return SyncReport(trade_id=trade_id, notes=["no such trade"])
            if trade.remaining_qty <= ZERO:
                report.protected = True
                report.notes.append("nothing to protect: the position is flat")
                return report
            if trade.sl_price is None:
                report.notes.append("the trade has no stop")
                return report
            symbol, side, stop = trade.symbol, trade.side, trade.sl_price
            ticket = trade.exchange_position_id
            outstanding = [
                leg
                for leg in await uow.trades.legs(trade_id)
                if leg.kind is LegKind.TP
                and leg.status not in (LegStatus.FILLED, LegStatus.CANCELLED, LegStatus.SUPERSEDED)
                and leg.target_price is not None
            ]
            last_tp = max(outstanding, key=lambda leg: leg.leg_index, default=None)
            desired_tp = last_tp.target_price if last_tp is not None else None

        position = await self._one_tp_position(adapter, symbol, side, ticket)
        if position is None:
            report.notes.append("the venue holds no such position")
            return report
        if position.stop_loss == stop and position.take_profit == desired_tp:
            report.protected = True
            report.already_correct.append(f"sl1@{stop.normalize():f}")
            return report

        try:
            await adapter.amend_protection(symbol, side, stop_loss=stop, take_profit=desired_tp)
        except PositionGoneError as exc:
            report.position_gone.append("sl1")
            report.notes.append(str(exc))
            return report
        except ExchangeError as exc:
            report.failed.append(f"sl1: {exc}")
            log.warning("bracket.one_tp_amend_failed", trade_id=trade_id, error=str(exc))
            return report

        report.protected = True
        report.replaced.append(f"sl1@{stop.normalize():f}")
        log.info(
            "bracket.one_tp_amended",
            trade_id=trade_id,
            stop=str(stop),
            take_profit=str(desired_tp),
        )
        return report

    async def _one_tp_position(
        self,
        adapter: ExchangeAdapter,
        symbol: str,
        side: Side,
        ticket: str | None,
    ) -> PositionSnapshot | None:
        def matching(positions: Sequence[PositionSnapshot]) -> PositionSnapshot | None:
            for position in positions:
                if position.side is not side:
                    continue
                if ticket is None or position.ticket is None:
                    return position
                if str(position.ticket) == str(ticket):
                    return position
            return None

        found = matching(await adapter.fetch_positions([symbol]))
        if found is None:
            # The cached account snapshot is written by the heartbeat; a
            # position opened seconds ago may not be in it yet.
            found = matching(await adapter.fetch_positions([symbol], fresh=True))
        return found

    async def _sync_locked(self, trade_id: int, adapter: ExchangeAdapter) -> SyncReport:
        report = SyncReport(trade_id=trade_id)

        # One transaction, and everything that outlives it is a value. The
        # desired legs are computed in here too, because computing them
        # needs the leg rows and those do not leave either.
        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover - checked by the caller
                return SyncReport(trade_id=trade_id, notes=["no such trade"])
            facts = TradeFacts.of(trade)
            orders = [OrderFact.of(row) for row in await uow.orders.for_trade(trade_id)]
            desired: list[DesiredLeg] = []
            if facts.remaining_qty > ZERO:
                desired = plan_protection(
                    trade=trade,
                    legs=list(await uow.trades.legs(trade_id)),
                    spec=adapter.spec(facts.symbol),
                    notes=report.notes,
                )

        if facts.remaining_qty <= ZERO:
            report.notes.append("nothing to protect: the position is flat")
            await self._retire_protection(adapter, facts, orders, report)
            return report

        await self._converge(facts, adapter, desired, orders, report)
        await self._record(trade_id, report)
        await self._retire_foreign_protection(adapter, trade_id, report)
        return report

    # ------------------------------------------------------------ convergence

    async def _converge(
        self,
        trade: TradeFacts,
        adapter: ExchangeAdapter,
        desired: Sequence[DesiredLeg],
        orders: Sequence[OrderFact],
        report: SyncReport,
    ) -> None:
        """Place what is missing, replace what is wrong, leave what is right."""
        spec = adapter.spec(trade.symbol)
        to_place: list[tuple[DesiredLeg, OrderFact | None]] = []
        for leg in desired:
            current = _current_for(orders, leg)
            if current is not None and _matches(current, leg, spec):
                report.already_correct.append(_label(leg))
                continue
            to_place.append((leg, current))

        if not to_place:
            report.protected = _stop_covers(trade, orders)
            return

        # Rows first, committed, then the request. The stop goes at the head of
        # the list because a missing take-profit is a disappointment and a
        # missing stop is an emergency.
        if (
            await self._take_crossed_rungs(trade, adapter, to_place, orders, report)
            and not to_place
        ):
            # Everything this convergence asked for was taken at the market.
            # Re-deriving the ladder -- and the stop's size -- for the
            # quantity that is left is the next sweep's whole job, and
            # protection rides on whatever was resting before this rung.
            report.protected = _stop_covers(trade, orders)
            return
        to_place.sort(key=lambda pair: 0 if pair[0].kind is LegKind.SL else pair[0].index)
        prepared = await self._write_intents(trade.id, to_place)
        if not prepared:
            return

        request = BracketRequest(
            symbol=trade.symbol,
            legs=tuple(item.request for item in prepared),
        )
        try:
            ack = await self._lifecycle.shield(
                adapter.place_bracket(request), name="place_bracket", trade_id=trade.id
            )
        except AmbiguousResultError as exc:
            await self._mark_all(trade, prepared, OrderStatus.UNKNOWN, str(exc))
            report.unknown.extend(item.label for item in prepared)
            log.error("bracket.ambiguous", trade_id=trade.id, error=str(exc))
            return
        except PositionGoneError as exc:
            await self._mark_all(trade, prepared, OrderStatus.REJECTED, str(exc))
            report.position_gone.extend(item.label for item in prepared)
            log.info("bracket.position_gone", trade_id=trade.id, error=str(exc))
            return
        except ExchangeError as exc:
            await self._mark_all(trade, prepared, OrderStatus.REJECTED, str(exc))
            report.failed.extend(f"{item.label}: {exc}" for item in prepared)
            log.warning("bracket.failed", trade_id=trade.id, error=str(exc))
            return

        await self._apply_bracket_ack(trade, prepared, ack, report)
        await self._retire_superseded(trade, adapter, prepared, report)

    # ------------------------------------------------------------ crossed rungs

    async def _take_crossed_rungs(
        self,
        trade: TradeFacts,
        adapter: ExchangeAdapter,
        to_place: list[tuple[DesiredLeg, OrderFact | None]],
        orders: Sequence[OrderFact],
        report: SyncReport,
    ) -> bool:
        """Demand what the market has already crossed, at the market.

        The levels to place were planned when the position did; the price has
        not waited. A rung the price is through is one the venue refuses to
        rest as a trigger -- and one whose target every resting leg would have
        taken the moment the price moved through its level. So each is closed
        at the market instead, and comes out of ``to_place`` whether its close
        succeeded or not: a refused take is retried as a take next sweep (the
        reconciliation is the failure mode of the trigger path), never as the
        trigger the venue will not carry.

        Returns whether anything was taken. The ladder for what is left is
        re-derived -- with its sizes -- by the next convergence, which is why
        this method does not re-size what remains: over-sized reduce-only
        legs are safe by the house rule, and re-planning inside the call that
        just moved the quantity it plans against is the kind of cleverness
        that keeps a bug.

        The gate is the entry. A rung the *market* passed while it was not
        resting is a target the market is handing over at a price at least as
        good as its level. A rung the *fill* left on the wrong side of what the
        position actually opened at -- an expiry chase, a slipped market order
        -- is not a target at all, and taking it would close in one sweep a
        trade the owner chose to open; those stay on the ordinary path.
        """
        if not to_place:
            return False
        try:
            mark = await adapter.mark_price(trade.symbol)
        except ExchangeError as exc:
            report.notes.append(f"could not read the mark price ({exc}); triggers only")
            return False

        crossed = [
            (leg, previous)
            for leg, previous in to_place
            if trigger_passed(trade.side, leg.kind, leg.price, mark)
            and (
                leg.kind is LegKind.SL
                or rung_beyond_entry(trade.side, leg.price, trade.avg_entry_price)
            )
        ]
        if not crossed:
            return False

        taken = ZERO
        for leg, _previous in crossed:
            to_place.remove((leg, _previous))
            if self._in_flight(orders, leg, report):
                continue
            if await self._take_at_market(trade, adapter, leg, mark, report):
                taken += leg.qty

        if taken > ZERO:
            report.notes.append(f"mark was {mark}; crossed rungs taken at the market")
            if taken >= trade.remaining_qty:
                # Flat. A stop for a flat position is the one order the
                # venues refuse simply, and it protects nothing.
                to_place.clear()
                report.notes.append("the position is flat after the takes")
        return True

    def _in_flight(self, orders: Sequence[OrderFact], leg: DesiredLeg, report: SyncReport) -> bool:
        """An order already en route for this leg: one close, never two.

        A leg whose close is unknown or still live is quantity the venue may
        yet receive once. Sending a second close would be reduce-only-, but
        the quantity could not be attributed cleanly between rows, and the
        first may be a trigger the venue has already fired -- the
        reconciliation sweep settles it before this does anything else.
        """
        mine = [
            order
            for order in sent(orders, leg.purpose)
            if order.position_leg_id == leg.position_leg_id
        ]
        if not mine:
            return False
        report.notes.append(
            f"{_label(leg)} already has an order in flight ({mine[-1].status.value})"
        )
        return True

    async def _take_at_market(
        self,
        trade: TradeFacts,
        adapter: ExchangeAdapter,
        leg: DesiredLeg,
        mark: Decimal,
        report: SyncReport,
    ) -> bool:
        """Close this rung's quantity at the market, immediately.

        The row and the state follow the closer's path exactly -- reduce-only
        market order, ack applied, trade recomputed from its rows, one read
        to settle an acknowledgement that said nothing -- so the P&L, the
        fees and the owner's news come from the ordinary fill machinery
        rather than from a special case.

        What the owner is told is a runningg registered as taken: the fill
        lands on the row, :func:`refresh` moves the leg, and the
        ``tp_hit``/``sl_hit`` announcements follow from there exactly as a
        trigger's would.
        """
        async with self._uow() as uow:
            trade_row = await uow.trades.get(trade.id)
            if trade_row is None:  # pragma: no cover - checked by the caller
                return False
            row = new_order_row(
                trade=trade_row,
                purpose=leg.purpose,
                leg=leg.index,
                order_type=OrderType.MARKET,
                side=closing_order_side(trade.side),
                amount=leg.qty,
                reduce_only=True,
                position_leg_id=leg.position_leg_id,
                request={"taken_at_market": "true", "mark": str(mark)},
            )
            uow.orders.add(row)
            client_order_id = row.client_order_id

        try:
            ack = await self._lifecycle.shield(
                adapter.close_position(
                    trade.symbol, trade.side, client_order_id=client_order_id, amount=leg.qty
                ),
                name="take_at_market",
                trade_id=trade.id,
            )
        except AmbiguousResultError as exc:
            async with self._uow() as uow:
                await mark_status(
                    uow,
                    exchange_account_id=trade.exchange_account_id,
                    client_order_id=client_order_id,
                    status=OrderStatus.UNKNOWN,
                    error=str(exc),
                )
            log.error(
                "bracket.take_ambiguous", trade_id=trade.id, label=_label(leg), error=str(exc)
            )
            return False
        except ExchangeError as exc:
            async with self._uow() as uow:
                await mark_status(
                    uow,
                    exchange_account_id=trade.exchange_account_id,
                    client_order_id=client_order_id,
                    status=OrderStatus.REJECTED,
                    error=str(exc),
                )
            report.failed.append(f"{_label(leg)}: {exc}")
            log.warning("bracket.take_failed", trade_id=trade.id, label=_label(leg), error=str(exc))
            return False

        async with self._uow() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=trade.exchange_account_id, client_order_id=client_order_id
            )
            if order is not None:
                apply_ack(order, ack)
            await refresh(uow, trade.id)
        # A close whose acknowledgement said nothing leaves a filling trade
        # looking unfilled. Same rule, same read as the closer's.
        await verify_ack(
            self._uow,
            adapter=adapter,
            account_id=trade.exchange_account_id,
            trade_id=trade.id,
            ack=ack,
            symbol=trade.symbol,
        )
        report.taken.append(_label(leg))
        log.info("bracket.taken_at_market", trade_id=trade.id, label=_label(leg), mark=str(mark))
        return True

    async def _write_intents(
        self, trade_id: int, pairs: Sequence[tuple[DesiredLeg, OrderFact | None]]
    ) -> list[_Prepared]:
        """One committed ``intent`` row per leg we are about to send.

        **The rung's plan is rewritten to what is actually sent.** A rung the
        venue would refuse for size is folded into the next one along by
        :func:`coalesce_below_minimum`, and two rungs that round onto one tick
        are merged by :func:`~src.domain.brackets.merge_colliding` -- so the
        surviving rung is placed for more than its ``position_leg`` row planned.
        ``position_leg`` CHECKs ``filled_qty <= planned_qty``, and nothing here
        used to move ``planned_qty``, so the order went to the venue, filled,
        and the fill could not be written: an IntegrityError on the flush that
        records it, repeating on every reconcile, with the position closed on
        the venue and still open here. Rewriting the plan is the honest half of
        coalescing -- the rung really is closing more than it was going to.
        """
        prepared: list[_Prepared] = []
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover
                return []
            rows = {row.id: row for row in await uow.trades.legs(trade_id)}
            side = closing_order_side(trade.side)
            for leg, previous in pairs:
                planned = rows.get(leg.position_leg_id) if leg.position_leg_id else None
                if planned is not None and planned.planned_qty != leg.qty:
                    planned.planned_qty = leg.qty
                row = new_order_row(
                    trade=trade,
                    purpose=leg.purpose,
                    leg=leg.index,
                    order_type=(
                        OrderType.STOP_MARKET
                        if leg.kind is LegKind.SL
                        else OrderType.TAKE_PROFIT_MARKET
                    ),
                    side=side,
                    amount=leg.qty,
                    trigger_price=leg.price,
                    reduce_only=True,
                    position_leg_id=leg.position_leg_id,
                    request={
                        "replaces": previous.client_order_id if previous is not None else None,
                        "sized_from_remaining": str(trade.remaining_qty),
                    },
                )
                uow.orders.add(row)
                prepared.append(
                    _Prepared(
                        label=_label(leg),
                        client_order_id=row.client_order_id,
                        previous=previous.client_order_id if previous is not None else None,
                        previous_exchange_id=(
                            previous.exchange_order_id if previous is not None else None
                        ),
                        request=ProtectiveRequest(
                            symbol=trade.symbol,
                            side=side,
                            amount=leg.qty,
                            client_order_id=row.client_order_id,
                            purpose=leg.purpose,
                            trigger_price=leg.price,
                        ),
                    )
                )
        return prepared

    async def _apply_bracket_ack(
        self, trade: TradeFacts, prepared: Sequence[_Prepared], ack: object, report: SyncReport
    ) -> None:
        """Record every leg's answer, and note which ones the venue refused."""
        placed = {item.client_order_id: item for item in getattr(ack, "placed", ())}
        failures = {item.client_order_id: item for item in getattr(ack, "failed", ())}
        # Neither placed nor refused: the venue never said. Kept apart from both
        # so a confirmed stop is not filed next to a take-profit in doubt.
        in_doubt = {item.client_order_id: item for item in getattr(ack, "unknown", ())}

        async with self._uow() as uow:
            for item in prepared:
                order = await uow.orders.get_by_client_id(
                    exchange_account_id=trade.exchange_account_id,
                    client_order_id=item.client_order_id,
                )
                if order is None:  # pragma: no cover
                    continue
                if item.client_order_id in placed:
                    apply_ack(order, placed[item.client_order_id])
                    (report.replaced if item.previous else report.placed).append(item.label)
                elif item.client_order_id in failures:
                    failure = failures[item.client_order_id]
                    order.status = OrderStatus.REJECTED
                    order.error_message = str(failure.reason)[:2000]
                    if getattr(failure, "position_gone", False):
                        report.position_gone.append(item.label)
                    else:
                        report.failed.append(f"{item.label}: {order.error_message}")
                elif item.client_order_id in in_doubt:
                    # UNKNOWN is in `UNSETTLED_ORDER_STATUSES`, so the
                    # reconciler settles this leg by `client_order_id` rather
                    # than this code guessing at it.
                    order.status = OrderStatus.UNKNOWN
                    order.error_message = str(in_doubt[item.client_order_id].reason)[:2000]
                    report.unknown.append(item.label)
                else:
                    # The adapter neither placed nor refused it, which means the
                    # request never reached that leg -- a stop earlier in the
                    # list raised. Not sent, so not in doubt.
                    order.status = OrderStatus.NOT_PLACED
                    report.failed.append(f"{item.label}: not attempted")

    async def _retire_superseded(
        self,
        trade: TradeFacts,
        adapter: ExchangeAdapter,
        prepared: Sequence[_Prepared],
        report: SyncReport,
    ) -> None:
        """Cancel the orders the new ones replaced -- and only after they are live.

        The order of operations is the whole point. For the moment both are on
        the venue the position is over-protected, which is harmless because both
        are reduce-only. Cancelling first would leave it *unprotected*, which is
        the Binance reference's trailing bug: it cancels the old stop, then fails
        to create the replacement, and the only trace is a log line.
        """
        for item in prepared:
            if item.previous is None or item.label not in report.replaced:
                continue
            try:
                await self._lifecycle.shield(
                    adapter.cancel_order(
                        trade.symbol,
                        client_order_id=item.previous,
                        exchange_order_id=item.previous_exchange_id,
                    ),
                    name="cancel_superseded",
                    trade_id=trade.id,
                )
            except ExchangeError as exc:
                # A stale protective order left live is safe: it is reduce-only,
                # and the replacement sits nearer the market so it triggers
                # first. Worth saying out loud, not worth failing over.
                report.notes.append(f"could not cancel {item.previous}: {exc}")
                continue
            async with self._uow() as uow:
                await mark_status(
                    uow,
                    exchange_account_id=trade.exchange_account_id,
                    client_order_id=item.previous,
                    status=OrderStatus.CANCELLED,
                )

    async def _retire_foreign_protection(
        self, adapter: ExchangeAdapter, trade_id: int, report: SyncReport
    ) -> None:
        """Take down the stop that rode in on the entry, once ours has replaced it.

        The attached stop is what makes the naked window zero: the venue holds
        it from the instant the position exists. But it is a field on the entry
        request, not an order we minted, so it has no row -- and an order with no
        row is one whose fill cannot reach the books. Left in place it is a
        second stop at the same price, and whichever of the two the venue happens
        to trigger decides whether this system can account for its own exit.
        That is not a coin worth flipping: it showed up as a closed position
        that the database still called open, which the reconciler then had to
        settle as `reconciled` because nothing could say which leg did it.

        So it comes down, under two conditions and never otherwise.

        **Ours has to be live first.** Same doctrine as replacing a trailed
        stop: for the moment both are on the venue the position is
        over-protected, which is harmless because both are reduce-only.
        Cancelling first would leave it unprotected.

        **No entry order may still be resting.** On a laddered entry the
        unfilled legs each carry their own attached stop, and that stop is the
        protection for the quantity that leg has yet to bring. Taking it away
        early would reintroduce exactly the window this design exists to close.

        **On BingX this finds nothing, and that is the correct outcome.** The
        venue gives a linked stop no client order id at all -- it comes back
        with ``None`` -- so it cannot be attributed to a trade, and this system
        does not cancel an order it cannot attribute. It does not need to: the
        duplicate is reduce-only, so whichever of the two triggers closes the
        position and the other becomes a no-op, and the venue clears it when the
        position goes. Verified against the demo account, where the book was
        empty after the close. The pass stays because a venue that *does* label
        its linked orders is a venue where leaving one behind would matter.
        """
        if not report.protected:
            return

        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover
                return
            symbol = trade.symbol
            orders = [OrderFact.of(row) for row in await uow.orders.for_trade(trade_id)]

        if live(orders, OrderPurpose.ENTRY):
            return

        known = {order.client_order_id for order in orders}
        try:
            resting = await adapter.fetch_open_orders(symbol)
        except ExchangeError as exc:  # pragma: no cover - venue-dependent
            report.notes.append(f"could not list open orders: {exc}")
            return

        for snapshot in resting:
            client_order_id = snapshot.client_order_id
            if client_order_id is None or client_order_id in known:
                continue
            if trade_id_of(client_order_id) != trade_id or not _is_protective(snapshot):
                continue
            if await self._cancel(
                adapter,
                symbol,
                client_order_id,
                report,
                exchange_order_id=snapshot.exchange_order_id,
            ):
                log.info(
                    "bracket.attached_stop_retired",
                    trade_id=trade_id,
                    client_order_id=client_order_id,
                )

    async def _retire_protection(
        self,
        adapter: ExchangeAdapter,
        trade: TradeFacts,
        orders: Sequence[OrderFact],
        report: SyncReport,
    ) -> None:
        """Take our protective orders off a position that no longer exists.

        Two passes, because there are two ways a protective order can exist.
        The ones we placed have rows and are cancelled by their client order id.
        The stop that rode on the *entry* order has no row at all -- it was a
        field on that request -- and the venue gives it an id of its own, so a
        second pass sweeps the venue's open orders for anything whose id says it
        belongs to this trade.

        Only this trade. In hedge mode a long and a short on one symbol are two
        positions with two sets of protection, and cancelling by symbol would
        strip the stop off the one still open. The trade id is read out of the
        client order id, which is exactly why it is encoded there.

        Nothing this system did not place is ever cancelled: an operator who put
        a manual stop on the venue meant it.

        **And never an entry.** Cancelling an unfilled entry is the expiry
        sweep's decision, taken against a deadline; this one is taken because a
        position is flat, and a trade whose entry has not filled yet is also
        flat. Running against BingX caught it: the second pass matched the live
        entry order by trade id and tried to cancel it, which was harmless only
        because that order had already filled. On a laddered entry it would have
        cancelled a leg the trade was still waiting for.
        """
        known = {order.client_order_id for order in orders}
        for order in sent(orders, OrderPurpose.SL, OrderPurpose.TP):
            if await self._cancel(
                adapter,
                order.symbol,
                order.client_order_id,
                report,
                exchange_order_id=order.exchange_order_id,
            ):
                async with self._uow() as uow:
                    await mark_status(
                        uow,
                        exchange_account_id=order.exchange_account_id,
                        client_order_id=order.client_order_id,
                        status=OrderStatus.CANCELLED,
                    )

        try:
            on_venue = await adapter.fetch_open_orders(trade.symbol)
        except ExchangeError as exc:  # pragma: no cover - venue-dependent
            report.notes.append(f"could not list open orders: {exc}")
            return

        for snapshot in on_venue:
            client_order_id = snapshot.client_order_id
            # `known` is every row of this trade, not just the protective ones:
            # an order we have a row for is settled through its row, and the
            # only thing this pass exists to catch is the attached stop, which
            # has no row at all.
            if client_order_id is None or client_order_id in known:
                continue
            if trade_id_of(client_order_id) != trade.id or not _is_protective(snapshot):
                continue
            await self._cancel(
                adapter,
                trade.symbol,
                client_order_id,
                report,
                exchange_order_id=snapshot.exchange_order_id,
            )

    async def _cancel(
        self,
        adapter: ExchangeAdapter,
        symbol: str,
        client_order_id: str,
        report: SyncReport,
        *,
        exchange_order_id: str | None = None,
    ) -> bool:
        """Cancel one order, by the venue's id when we have it.

        BingX resolves a cancel by its own order id; the client id goes along as
        a parameter and is not what it looks the order up by. Where the id came
        from a snapshot the venue just handed us, passing it is free and is the
        difference between a cancel that works and one that reports the order
        does not exist.
        """
        try:
            await adapter.cancel_order(
                symbol, client_order_id=client_order_id, exchange_order_id=exchange_order_id
            )
        except ExchangeError as exc:  # pragma: no cover - venue-dependent
            report.notes.append(f"could not cancel {client_order_id}: {exc}")
            return False
        report.notes.append(f"cancelled {client_order_id}")
        return True

    async def _mark_all(
        self, trade: TradeFacts, prepared: Sequence[_Prepared], status: OrderStatus, error: str
    ) -> None:
        async with self._uow() as uow:
            for item in prepared:
                await mark_status(
                    uow,
                    exchange_account_id=trade.exchange_account_id,
                    client_order_id=item.client_order_id,
                    status=status,
                    error=error,
                )

    async def _record(self, trade_id: int, report: SyncReport) -> None:
        """Update the trade's protection flag and tell the owner if it is bad news."""
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover
                return
            orders = list(await uow.orders.for_trade(trade_id))
            covered = _stop_covers(TradeFacts.of(trade), [OrderFact.of(row) for row in orders])
            report.protected = covered

            # Only ever raise the flag from evidence, and only ever lower it
            # from evidence too. A stop that the venue attached to the entry
            # order counts, which is why this does not simply overwrite.
            if covered and not trade.sl_confirmed:
                trade.sl_confirmed = True

            for leg in await uow.trades.legs(trade_id):
                if leg.status is LegStatus.PENDING and any(
                    order.position_leg_id == leg.id and order.status.is_live for order in orders
                ):
                    leg.status = LegStatus.ACTIVE

            if report.failed:
                await uow.outbox.enqueue(
                    kind=NotificationKind.PROTECTION_FAILED
                    if not covered
                    else NotificationKind.ORDER_FAILED,
                    payload={
                        "trade_id": trade_id,
                        "symbol": trade.symbol,
                        "protected": covered,
                        "failed": report.failed,
                    },
                    dedupe_key=_failure_dedupe_key(trade_id, report),
                    correlation_id=trade.correlation_id,
                )

        log.info(
            "bracket.synced",
            trade_id=trade_id,
            placed=report.placed,
            replaced=report.replaced,
            unchanged=len(report.already_correct),
            failed=report.failed,
            position_gone=report.position_gone,
            protected=report.protected,
        )


@dataclass(frozen=True, slots=True)
class _Prepared:
    """A committed intent row and the request that will be sent for it."""

    label: str
    client_order_id: str
    previous: str | None
    previous_exchange_id: str | None
    request: ProtectiveRequest


# ---------------------------------------------------------------------------
# The pure part
# ---------------------------------------------------------------------------


def plan_protection(
    *,
    trade: Trade,
    legs: Sequence[PositionLeg],
    spec: SymbolSpec,
    notes: list[str] | None = None,
) -> list[DesiredLeg]:
    """What this position's protective orders ought to be, right now.

    Pure: it reads rows and a market spec and returns values. Every rule that
    decides where real money's protection sits is therefore testable without a
    venue, which is the same reason the gates and the sizing are pure.
    """
    remaining = trade.remaining_qty
    if remaining <= ZERO or trade.sl_price is None:
        return []

    desired: list[DesiredLeg] = [
        DesiredLeg(
            kind=LegKind.SL,
            index=1,
            price=trade.sl_price,
            qty=remaining,
            position_leg_id=_leg_id(legs, LegKind.SL, 1),
        )
    ]

    ladder = plan_ladder(trade=trade, legs=legs, spec=spec, notes=notes)
    desired.extend(ladder)
    return desired


def plan_ladder(
    *,
    trade: Trade,
    legs: Sequence[PositionLeg],
    spec: SymbolSpec,
    notes: list[str] | None = None,
) -> list[DesiredLeg]:
    """The take-profit rungs still owed, sized to what the position still holds.

    A rung that has already filled is *done*: it drops out and its share is
    spread across the ones that remain. Recomputing it back in would place an
    order at a price the market has already gone through, which fills instantly
    -- economically defensible, and not what anybody meant.
    """
    outstanding = [
        leg
        for leg in legs
        if leg.kind is LegKind.TP
        and leg.status not in (LegStatus.FILLED, LegStatus.CANCELLED, LegStatus.SUPERSEDED)
        and leg.target_price is not None
    ]
    if not outstanding:
        return []

    outstanding.sort(key=lambda leg: leg.leg_index)
    rungs = coalesce_below_minimum(
        build_ladder(
            filled_qty=trade.remaining_qty,
            targets=tuple(leg.target_price for leg in outstanding if leg.target_price is not None),
            shares_pct=tuple(leg.share_pct or ZERO for leg in outstanding),
            side=trade.side,
            market=spec,
        ),
        spec=spec,
        notes=notes,
    )

    by_price = {leg.target_price: leg for leg in outstanding}
    return [
        DesiredLeg(
            kind=LegKind.TP,
            index=(by_price[rung.price].leg_index if rung.price in by_price else rung.index),
            price=rung.price,
            qty=rung.qty,
            position_leg_id=(by_price[rung.price].id if rung.price in by_price else None),
        )
        for rung in rungs
    ]


def coalesce_below_minimum(
    rungs: Sequence[TargetLeg], *, spec: SymbolSpec, notes: list[str] | None = None
) -> list[TargetLeg]:
    """Fold rungs the venue would refuse into the next one along.

    Two floors apply and the binding one is whichever is larger -- on BingX BTC
    the 2 USDT minimum notional is not the constraint, the 0.0001 BTC minimum
    quantity is, and it is worth about 7 USDT. A three-rung ladder on a small
    position regularly produces a first rung under both.

    Merging forward keeps the *last* rung whole, which is the one that has to
    close the residual: a ladder that does not add up to the position leaves
    dust that can never be traded out of. If even the merged total is below the
    floor, no take-profit is placed at all and the position runs to its stop --
    said out loud in ``notes``, because a position with no target is something
    the owner should be told about rather than left to notice.
    """
    if not rungs:
        return []

    kept: list[TargetLeg] = []
    carried = ZERO
    for rung in rungs:
        qty = rung.qty + carried
        floor = spec.min_tradable_amount(rung.price)
        if qty < floor:
            carried = qty
            if notes is not None:
                notes.append(
                    f"tp{rung.index} at {rung.price} is below the venue minimum "
                    f"({qty} < {floor}); folded into the next rung"
                )
            continue
        carried = ZERO
        kept.append(
            TargetLeg(index=rung.index, price=rung.price, qty=qty, share_pct=rung.share_pct)
        )

    if carried > ZERO and kept:
        # The tail was too small on its own; give it to the rung before it so
        # the ladder still closes the whole position.
        last = kept[-1]
        kept[-1] = TargetLeg(
            index=last.index, price=last.price, qty=last.qty + carried, share_pct=last.share_pct
        )
    elif carried > ZERO and notes is not None:
        notes.append(
            f"no take-profit rung reaches the venue minimum for {carried}; "
            "the position will run to its stop"
        )
    return kept


def _leg_id(legs: Sequence[PositionLeg], kind: LegKind, index: int) -> int | None:
    for leg in legs:
        if leg.kind is kind and leg.leg_index == index:
            return int(leg.id)
    return None


def _current_for(orders: Sequence[OrderFact], leg: DesiredLeg) -> OrderFact | None:
    """The order currently holding this logical leg, if there is one.

    Matched on the leg row rather than on price, because price is what we are
    about to change. The MT reference matches a fill back to a rung by comparing
    prices to within 1e-6 -- a forex assumption that does not survive a crypto
    fill, where the executed price routinely differs from the trigger.
    """
    candidates = [
        order
        for order in sent(orders, leg.purpose)
        if order.position_leg_id == leg.position_leg_id and leg.position_leg_id is not None
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda order: order.id)


def _matches(order: OrderFact, leg: DesiredLeg, spec: SymbolSpec) -> bool:
    """Is the live order already the one we want?

    Quantity is compared at the venue's own step size. Re-placing a stop because
    it is one satoshi out would be a round trip, a cancelled order and a moment
    of over-protection, bought with nothing.
    """
    if order.status not in (OrderStatus.SUBMITTED, OrderStatus.OPEN):
        return False
    if order.trigger_price != leg.price:
        return False
    return abs(order.amount - leg.qty) < spec.step_size


def _stop_covers(trade: TradeFacts, orders: Sequence[OrderFact]) -> bool:
    """Does a stop we can see cover everything the position still holds?

    ``sl_confirmed`` set by the entry's attached stop counts: the venue is
    holding it, we simply do not own an order row for it. What must never count
    is an order in ``unknown`` -- protection whose existence is a question is
    not protection.
    """
    remaining = trade.remaining_qty
    if remaining <= ZERO:
        return True
    covered = total_amount(live(orders, OrderPurpose.SL))
    if covered >= remaining:
        return True
    return trade.sl_confirmed and not any(
        order.purpose is OrderPurpose.SL and order.status is OrderStatus.UNKNOWN for order in orders
    )


def _is_protective(snapshot: OrderSnapshot) -> bool:
    """Is this venue-side order one that closes a position rather than opens one?

    Reduce-only is the honest signal, and a trigger price is the fallback for a
    venue that does not report the flag on a linked stop. An entry order has
    neither, which is what keeps this sweep off it.
    """
    return snapshot.reduce_only or snapshot.trigger_price is not None


def _label(leg: DesiredLeg) -> str:
    # Plain digits. A price that came out of a Numeric(36,18) column prints as
    # "77135.000000000000000000", and these labels are read in the owner's
    # Telegram ("sl1@77135.000000000000000000 ...") as well as in the log.
    price = leg.price.normalize()
    return f"{leg.kind.value}{leg.index}@{price:f}"


def _failure_dedupe_key(trade_id: int, report: SyncReport) -> str:
    """One alert per combination of failed legs, not one per sweep.

    The convergence re-derives its failures every sweep, and a leg the venue
    refuses keeps being refused until the market or the code moves. Without a
    key each sweep sent its own identical message: trade 568's doomed
    take-profit reached the owner every thirty seconds for hours. The key is
    the trade plus the failed legs' labels, so a *newly* failing leg -- or a
    leg recovering, only for the remaining ones to fail -- is a different key
    and tells the owner at once. The full reason text still goes in the
    payload and onto the order rows regardless.
    """
    labels = sorted({entry.split(":", 1)[0] for entry in report.failed})
    digest = hashlib.blake2b(",".join(labels).encode(), digest_size=8).hexdigest()
    return f"order_failed:{trade_id}:{digest}"


__all__ = [
    "BracketManager",
    "DesiredLeg",
    "SyncReport",
    "TradeFacts",
    "coalesce_below_minimum",
    "plan_ladder",
    "plan_protection",
]
