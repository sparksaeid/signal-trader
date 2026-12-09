"""Moving the stop when a target fills.

The behaviour the client approved, from the MT project: **on TP1 the stop moves
to entry; on TP2 of a three-target signal it moves to TP1.** Both are already
expressed as data in ``risk_profile.trailing_rules`` and interpreted by
:func:`src.domain.brackets.evaluate_trailing`, which is pure. This module is the
part that has to touch the world: it decides when to ask, gives the interpreter
the right numbers, and turns its answer into an order.

Four details carry the weight, and each is a bug somewhere else.

**Break-even means the price it actually filled at.** ``trade.avg_entry_price``,
not the entry the channel wrote. MT is explicit about this -- it moves to
``pos.execution_price`` -- and it matters most on exactly the trades where it is
easiest to get wrong: a market entry into a fast move fills somewhere other than
the number in the message, and a "break-even" stop at that number is a small
loss or a small win chosen at random.

**The rules come from the trade, not from the profile.** They were frozen onto
``trade.risk_profile_snapshot`` when the decision was taken. Reading the live
profile would mean an owner editing their settings silently changes how a
position that is already open will be managed -- and MT gets this right too,
snapshotting the strategy onto the row at placement time.

**A fill is matched to a rung by order id, never by price.** MT compares the
executed price against the target to within 1e-6, which is a forex assumption; a
crypto take-profit is a trigger order and its fill price routinely differs from
its trigger. Here the rung is known because the order that filled carries its
``position_leg_id``.

**Moving the stop is not this module's job either.** It writes the new price on
the trade and asks the bracket manager to converge, which places the
replacement before cancelling the old one. The alternative -- cancel, then
create -- is the Binance reference's trailing bug: when the create fails, the
position is running with no stop and the only trace is a log line.

The invariant underneath all of it, enforced in :func:`~src.domain.brackets.improves`:
**a stop only ever moves toward profit.** A rule may propose anything; a
proposal that widens the risk is simply not taken.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from src.config.logging import get_logger
from src.db.uow import UnitOfWorkFactory
from src.domain.brackets import StopMove, TrailingContext, evaluate_trailing
from src.domain.enums import AuditActor, LegKind, NotificationKind, TradeStatus
from src.domain.money import ZERO
from src.exchanges.models import SymbolSpec
from src.runtime.adapters import AdapterPool
from src.trading.bracket import BracketManager, SyncReport

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class TrailResult:
    """What one take-profit fill did to the stop."""

    trade_id: int
    tp_index: int
    move: StopMove | None = None
    applied: bool = False
    problems: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    sync: SyncReport | None = None

    @property
    def moved(self) -> bool:
        return self.applied and self.move is not None


@dataclass(slots=True)
class _Inputs:
    """Everything the pure interpreter needs, read out of its transaction."""

    side: Any
    entry_price: Decimal
    current_stop: Decimal
    target_prices: tuple[Decimal, ...]
    rules: list[dict[str, Any]]
    enabled: bool
    correlation_id: str | None
    symbol: str
    account_id: int
    notes: list[str] = field(default_factory=list)


class TrailingEngine:
    """Turns a filled target into a moved stop, or into a reason it did not move."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        adapters: AdapterPool,
        brackets: BracketManager,
    ) -> None:
        self._uow = uow_factory
        self._adapters = adapters
        self._brackets = brackets

    async def on_target_filled(self, trade_id: int, tp_index: int) -> TrailResult:
        """A take-profit rung filled. Decide whether the stop should move.

        Idempotent by construction rather than by bookkeeping: the interpreter
        refuses any proposal that does not improve on the stop already in place,
        so replaying the same fill proposes the same price and changes nothing.
        MT needs a persisted set of processed deal tickets for this; here the
        current stop *is* the record of what has already been applied.
        """
        prepared = await self._read(trade_id, tp_index)
        if isinstance(prepared, TrailResult):
            return prepared

        adapter = self._adapters.find(prepared.account_id)
        if adapter is None:
            return TrailResult(
                trade_id=trade_id,
                tp_index=tp_index,
                notes=("the account has no started adapter",),
            )
        spec: SymbolSpec = adapter.spec(prepared.symbol)

        move, problems = evaluate_trailing(
            prepared.rules,
            TrailingContext(
                side=prepared.side,
                entry_price=prepared.entry_price,
                current_stop=prepared.current_stop,
                tp_index=tp_index,
                target_prices=prepared.target_prices,
                market=spec,
            ),
        )
        for problem in problems:
            # Surfaced, never silent, and never fatal. A profile with a typo in
            # one rule must not stop a real position from being managed by the
            # rules that are fine.
            log.warning("trailing.rule_unusable", trade_id=trade_id, detail=problem)

        if move is None:
            return TrailResult(
                trade_id=trade_id,
                tp_index=tp_index,
                problems=tuple(problems),
                notes=(*prepared.notes, "no rule proposed a better stop"),
            )

        await self._write(trade_id, tp_index, move, previous=prepared.current_stop)
        # The bracket manager owns the order. It sees a stop price that no
        # longer matches the live order, places the replacement, and only then
        # cancels what it replaced.
        report = await self._brackets.sync(trade_id)

        log.info(
            "trailing.moved",
            trade_id=trade_id,
            tp_index=tp_index,
            from_price=str(prepared.current_stop),
            to_price=str(move.new_stop),
            rule=move.reason,
            replaced=report.replaced,
        )
        return TrailResult(
            trade_id=trade_id,
            tp_index=tp_index,
            move=move,
            applied=True,
            problems=tuple(problems),
            sync=report,
        )

    # ------------------------------------------------------------- internal

    async def _read(self, trade_id: int, tp_index: int) -> _Inputs | TrailResult:
        """Read the trade out into values, and say why if it cannot be trailed."""
        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:
                return TrailResult(trade_id=trade_id, tp_index=tp_index, notes=("no such trade",))
            if trade.avg_entry_price is None or trade.sl_price is None:
                return TrailResult(
                    trade_id=trade_id,
                    tp_index=tp_index,
                    notes=("the trade has no fill price or no stop to move",),
                )
            if trade.status is TradeStatus.CLOSED or trade.remaining_qty <= ZERO:
                # The last target can be the whole position. Moving the stop to
                # the previous rung then is a message about a position that no
                # longer exists -- and the venue only holds one TP, so the last
                # rung is exactly the one that arrives with nothing left.
                return TrailResult(
                    trade_id=trade_id,
                    tp_index=tp_index,
                    notes=("the position is flat; there is no stop to move",),
                )

            profile = (trade.risk_profile_snapshot or {}).get("profile") or {}
            enabled = bool(profile.get("trailing_enabled", False))
            rules = list(profile.get("trailing_rules") or [])

            # Every target the *signal* carried, filled ones included. The rules
            # count them -- "on TP2, but only on a three-target signal" -- and
            # counting only what is left would make that condition come true
            # later, on a ladder that has already been partly taken.
            targets = tuple(
                leg.target_price
                for leg in sorted(await uow.trades.legs(trade_id), key=lambda row: row.leg_index)
                if leg.kind is LegKind.TP and leg.target_price is not None
            )
            inputs = _Inputs(
                side=trade.side,
                entry_price=trade.avg_entry_price,
                current_stop=trade.sl_price,
                target_prices=targets,
                rules=rules,
                enabled=enabled,
                correlation_id=trade.correlation_id,
                symbol=trade.symbol,
                account_id=int(trade.exchange_account_id),
            )

        if not inputs.enabled:
            return TrailResult(
                trade_id=trade_id,
                tp_index=tp_index,
                notes=("trailing is switched off for this trade's profile",),
            )
        if not inputs.rules:
            return TrailResult(
                trade_id=trade_id, tp_index=tp_index, notes=("the profile carries no rules",)
            )
        return inputs

    async def _write(
        self, trade_id: int, tp_index: int, move: StopMove, *, previous: Decimal
    ) -> None:
        """Record the new stop, and say so once.

        ``initial_sl_price`` is deliberately untouched: it is what the risk was
        measured against, and every R-multiple in every report is computed from
        it. Overwriting it when the stop trails is how a stopped-at-break-even
        trade comes to look like a full loss.
        """
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover - read a moment ago
                return
            trade.sl_price = move.new_stop

            await uow.audit.record(
                actor=AuditActor.SYSTEM,
                action="trade.stop_trailed",
                entity_type="trade",
                entity_id=trade_id,
                before={"sl_price": str(previous)},
                after={"sl_price": str(move.new_stop), "rule": move.reason},
                correlation_id=trade.correlation_id,
            )
            await uow.outbox.enqueue(
                kind=NotificationKind.TRAILING_MOVED,
                payload={
                    "trade_id": trade_id,
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "tp_index": tp_index,
                    "from": str(previous),
                    "to": str(move.new_stop),
                    "rule": move.reason,
                },
                # One notification per rung, however many times the fill is
                # delivered. The stop itself is idempotent; the message is not.
                dedupe_key=f"trail:{trade_id}:{tp_index}",
                correlation_id=trade.correlation_id,
            )


__all__ = ["TrailResult", "TrailingEngine"]
