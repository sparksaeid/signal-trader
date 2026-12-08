"""Take-profit rungs a venue cannot hold on the position.

MT5 attaches one take-profit to a position. The profile can still describe a
ladder: the **last** rung rides on the entry (so the broker holds protection even
if this process dies), and the earlier rungs are closed at market when their
price is reached. Without this loop the planner built TP1/TP2/TP3 and the
executor attached only TP1, silently discarding the rest.

This is deliberately small and slow. It only looks at accounts whose adapter
says it cannot hold multiple targets, only at active trades, and only at rungs
before the last. A close order is written with ``purpose=TP`` and
``position_leg_id`` before it is sent, so the fills reconciler marks the rung
filled and a second pass does not close it twice.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from src.config.logging import get_logger
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    AuditActor,
    ExitReason,
    LegKind,
    LegStatus,
    OrderPurpose,
    Side,
)
from src.exchanges.errors import ExchangeError
from src.runtime.adapters import AdapterPool
from src.trading.closer import Closer

log = get_logger(__name__)

#: How often a crossed rung is looked for. The last rung is held at the venue and
#: the stop is attached to the position, so this is profit-taking latency, not
#: protection latency. Five seconds is one MT5 command timeout's worth of slack
#: without turning a quiet account into a ping per second.
CHECK_SECONDS = 5.0


@dataclass(frozen=True, slots=True)
class _Rung:
    id: int
    index: int
    target: Decimal
    qty: Decimal


@dataclass(frozen=True, slots=True)
class _Candidate:
    trade_id: int
    account_id: int
    symbol: str
    side: Side
    remaining: Decimal
    rungs: tuple[_Rung, ...]
    live_legs: frozenset[int]


class TargetManager:
    """Closes the earlier rungs of a multi-target trade on a one-TP venue."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        adapters: AdapterPool,
        closer: Closer,
        *,
        interval: float = CHECK_SECONDS,
    ) -> None:
        self._uow = uow_factory
        self._adapters = adapters
        self._closer = closer
        self._interval = interval

    async def run(self) -> None:
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                # One bad symbol must not take the loop down; the next pass
                # sees the same legs and the venue has not moved.
                log.exception("targets.loop_failed")
            await asyncio.sleep(self._interval)

    async def run_once(self) -> int:
        candidates = await self._candidates()
        if not candidates:
            return 0
        taken = 0
        for candidate in candidates:
            adapter = self._adapters.find(candidate.account_id)
            if adapter is None or adapter.capabilities.multi_target_positions:
                continue
            try:
                mark = await adapter.mark_price(candidate.symbol)
            except ExchangeError as exc:
                log.warning(
                    "targets.mark_failed",
                    trade_id=candidate.trade_id,
                    symbol=candidate.symbol,
                    error=str(exc),
                )
                continue
            remaining = candidate.remaining
            for rung in candidate.rungs:
                if rung.id in candidate.live_legs:
                    continue
                crossed = (
                    mark >= rung.target if candidate.side is Side.LONG else mark <= rung.target
                )
                if not crossed:
                    continue
                qty = min(rung.qty, remaining)
                if qty <= Decimal("0"):
                    continue
                result = await self._closer.close(
                    candidate.trade_id,
                    quantity=qty,
                    reason=ExitReason.TP,
                    actor=AuditActor.SYSTEM,
                    target_leg_id=rung.id,
                )
                if result.accepted:
                    taken += 1
                    remaining -= qty
                    log.info(
                        "targets.taken",
                        trade_id=candidate.trade_id,
                        symbol=candidate.symbol,
                        index=rung.index,
                        qty=str(qty),
                        mark=str(mark),
                    )
                if remaining <= Decimal("0"):
                    break
        return taken

    async def _candidates(self) -> tuple[_Candidate, ...]:
        async with self._uow.read_only() as uow:
            trades = await uow.trades.get_active()
            out: list[_Candidate] = []
            for trade in trades:
                if trade.remaining_qty <= Decimal("0"):
                    continue
                legs = await uow.trades.legs(int(trade.id))
                tps = sorted(
                    (
                        leg
                        for leg in legs
                        if leg.kind is LegKind.TP
                        and leg.target_price is not None
                        and leg.status
                        not in (LegStatus.FILLED, LegStatus.CANCELLED, LegStatus.SUPERSEDED)
                    ),
                    key=lambda leg: leg.leg_index,
                )
                # The last rung is the broker's attached TP. With one rung
                # there is nothing for this loop to do.
                if len(tps) < 2:
                    continue
                orders = await uow.orders.for_trade(int(trade.id))
                live = frozenset(
                    int(order.position_leg_id)
                    for order in orders
                    if order.position_leg_id is not None
                    and order.purpose is OrderPurpose.TP
                    and order.status.is_live
                )
                out.append(
                    _Candidate(
                        trade_id=int(trade.id),
                        account_id=int(trade.exchange_account_id),
                        symbol=trade.symbol,
                        side=trade.side,
                        remaining=trade.remaining_qty,
                        rungs=tuple(_rung_of(leg) for leg in tps[:-1]),
                        live_legs=live,
                    )
                )
            return tuple(out)


def _rung_of(leg: Any) -> _Rung:
    assert leg.target_price is not None
    return _Rung(
        id=int(leg.id),
        index=int(leg.leg_index),
        target=leg.target_price,
        qty=leg.planned_qty,
    )


__all__ = ["CHECK_SECONDS", "TargetManager"]
