"""The invariant: a position may not exist without a stop for longer than 2 s.

Everything else in this system is arranged so that this rarely fires. The stop
rides on the entry order, so on BingX the naked window is zero by construction;
the bracket manager converges on every fill; the reconciler sweeps on a timer.
This loop exists for the cases none of that covers -- a venue that dropped the
attached stop, a bracket leg the venue refused, a process that came back up to
find a position it had not finished protecting.

It runs at 1 Hz against a partial index over exactly the rows it wants, so it is
cheap enough to be boring, and ``sst_unprotected_position_seconds`` is the
single most important safety metric this project has.

**Escalation is bounded and then decisive.** Three attempts to place the stop,
each a full bracket convergence. If the position is still unprotected after
that, the trade's own risk profile decides -- and the decision was frozen onto
the trade when it was opened, so changing the setting later cannot change what
happens to a position that is already in trouble:

* ``close`` (the default) -- market-close the position. A trade that cannot be
  protected is not a trade this system is willing to hold.
* ``alert_only`` -- leave it, mark it ``protection_failed``, and tell the owner
  loudly. For someone who would rather manage it by hand than be flattened.

**Only positions this system opened.** A position adopted by the reconciler --
one the owner opened in the venue's own app -- has no stop of ours and never
had one. Escalating it would mean closing somebody's position because we do not
understand it, which is the opposite of safe.

The Binance reference has no watchdog: when its stop placement fails, the
exception is caught by a method-level handler, the position runs unprotected and
the only trace is a log line. The XT one has no background loop at all.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from dataclasses import dataclass, field
from decimal import Decimal

from src.config.logging import get_logger
from src.db.base import utcnow
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    AuditActor,
    ExitReason,
    NotificationKind,
    OnUnprotected,
    OrderPurpose,
    OrderStatus,
    OrderType,
    TradeStatus,
)
from src.domain.money import ZERO
from src.exchanges.errors import ExchangeError
from src.runtime.adapters import AdapterPool
from src.runtime.lifecycle import Lifecycle
from src.trading.bracket import BracketManager
from src.trading.entries import closing_order_side
from src.trading.orders import apply_ack, new_order_row

log = get_logger(__name__)

#: How long a position may hold without a confirmed stop before it is a problem.
GRACE_SECONDS = 2.0

#: How often the sweep runs. One second: the grace period is two, so a breach is
#: noticed within a tick of becoming one.
TICK_SECONDS = 1.0

#: Attempts to place the stop before the profile's escalation applies. Three,
#: because a transient venue error usually clears on the second and a fourth
#: attempt has never told us anything the third did not.
MAX_ATTEMPTS = 3


@dataclass(slots=True)
class Breach:
    """One position seen without a stop, and what has been tried about it."""

    trade_id: int
    symbol: str
    first_seen: dt.datetime
    attempts: int = 0
    escalated: bool = False
    notes: list[str] = field(default_factory=list)

    def seconds_unprotected(self, now: dt.datetime) -> float:
        return (now - self.first_seen).total_seconds()


class ProtectionWatchdog:
    """Finds unprotected positions, protects them, and escalates if it cannot."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        adapters: AdapterPool,
        brackets: BracketManager,
        *,
        lifecycle: Lifecycle | None = None,
        tick_seconds: float = TICK_SECONDS,
        grace_seconds: float = GRACE_SECONDS,
    ) -> None:
        self._uow = uow_factory
        self._adapters = adapters
        self._brackets = brackets
        self._lifecycle = lifecycle or Lifecycle()
        self._tick = tick_seconds
        self._grace = grace_seconds
        #: In memory on purpose. A restart re-arms every counter, which is the
        #: right behaviour: the new process has not tried anything yet, and the
        #: reconciler has already run before this loop starts.
        self._breaches: dict[int, Breach] = {}

    @property
    def breaches(self) -> dict[int, Breach]:
        """What is currently unprotected. Read by the health endpoint."""
        return dict(self._breaches)

    # ------------------------------------------------------------------ run

    async def run(self) -> None:
        """Sweep until cancelled."""
        log.info("watchdog.started", tick_seconds=self._tick, grace_seconds=self._grace)
        while True:
            try:
                await self.sweep()
            except Exception:
                # A watchdog that dies is worse than one that is wrong, because
                # nothing else is watching this.
                log.exception("watchdog.sweep_failed")
            await asyncio.sleep(self._tick)

    async def sweep(self) -> list[Breach]:
        """One pass. Returns the breaches it acted on."""
        now = utcnow()
        cutoff = now - dt.timedelta(seconds=self._grace)

        async with self._uow.read_only() as uow:
            rows = [
                (
                    int(trade.id),
                    trade.symbol,
                    trade.opened_at or now,
                    (trade.risk_profile_snapshot or {}).get("profile", {}).get("on_unprotected"),
                    trade.initial_sl_price is not None,
                )
                for trade in await uow.trades.unprotected(older_than=cutoff)
            ]

        seen: set[int] = set()
        acted: list[Breach] = []
        for trade_id, symbol, opened_at, policy, ours in rows:
            seen.add(trade_id)
            breach = self._breaches.setdefault(
                trade_id, Breach(trade_id=trade_id, symbol=symbol, first_seen=opened_at)
            )
            if not ours:
                # Adopted from the venue: it never had a stop of ours, and
                # flattening someone's own position because we do not
                # understand it is not a safety measure.
                if not breach.escalated:
                    breach.escalated = True
                    breach.notes.append("adopted position; not managed by the watchdog")
                    log.info("watchdog.skipping_adopted", trade_id=trade_id, symbol=symbol)
                continue
            acted.append(await self._handle(breach, policy, now))

        for trade_id in set(self._breaches) - seen:
            resolved = self._breaches.pop(trade_id)
            log.info(
                "watchdog.protected",
                trade_id=trade_id,
                attempts=resolved.attempts,
                unprotected_seconds=round(resolved.seconds_unprotected(now), 2),
            )
        return acted

    async def _handle(self, breach: Breach, policy: str | None, now: dt.datetime) -> Breach:
        if breach.escalated:
            return breach

        log.warning(
            "watchdog.unprotected",
            trade_id=breach.trade_id,
            symbol=breach.symbol,
            attempt=breach.attempts + 1,
            unprotected_seconds=round(breach.seconds_unprotected(now), 2),
        )
        breach.attempts += 1
        report = await self._brackets.sync(breach.trade_id)
        if report.protected:
            return breach
        breach.notes.extend(report.failed or report.notes)

        if breach.attempts < MAX_ATTEMPTS:
            return breach

        breach.escalated = True
        chosen = OnUnprotected(policy) if policy in set(OnUnprotected) else OnUnprotected.CLOSE
        if chosen is OnUnprotected.CLOSE:
            await self._emergency_close(breach)
        else:
            await self._alert_only(breach)
        return breach

    # ------------------------------------------------------------ escalation

    async def _emergency_close(self, breach: Breach) -> None:
        """Flatten a position that cannot be protected.

        Recorded before it is sent, like every other order here: the close gets
        a row and a client order id first, so a timeout leaves something the
        reconciler can settle rather than a market order nobody can account for.
        """
        log.error(
            "watchdog.emergency_close",
            trade_id=breach.trade_id,
            symbol=breach.symbol,
            attempts=breach.attempts,
            notes=breach.notes,
        )

        async with self._uow() as uow:
            trade = await uow.trades.get(breach.trade_id)
            if trade is None or trade.remaining_qty <= ZERO:
                return
            trade.status = TradeStatus.EMERGENCY_CLOSING
            row = new_order_row(
                trade=trade,
                purpose=OrderPurpose.CLOSE,
                leg=1,
                order_type=OrderType.MARKET,
                side=closing_order_side(trade.side),
                amount=trade.remaining_qty,
                reduce_only=True,
                request={"reason": "unprotected", "notes": breach.notes},
            )
            uow.orders.add(row)
            await uow.audit.record(
                actor=AuditActor.SYSTEM,
                action="trade.emergency_close",
                entity_type="trade",
                entity_id=trade.id,
                after={"attempts": breach.attempts, "notes": breach.notes},
                correlation_id=trade.correlation_id,
            )
            await uow.outbox.enqueue(
                kind=NotificationKind.PROTECTION_FAILED,
                payload={
                    "trade_id": breach.trade_id,
                    "symbol": breach.symbol,
                    "action": "emergency_close",
                    "attempts": breach.attempts,
                    "notes": breach.notes,
                },
                dedupe_key=f"unprotected:{breach.trade_id}",
                correlation_id=trade.correlation_id,
            )
            account_id = int(trade.exchange_account_id)
            symbol = trade.symbol
            side = trade.side
            amount: Decimal = trade.remaining_qty
            client_order_id = row.client_order_id

        adapter = self._adapters.find(account_id)
        if adapter is None:  # pragma: no cover - the pool is built at startup
            log.error("watchdog.no_adapter", trade_id=breach.trade_id, account_id=account_id)
            return

        try:
            ack = await self._lifecycle.shield(
                adapter.close_position(
                    symbol, side, client_order_id=client_order_id, amount=amount
                ),
                name="emergency_close",
                trade_id=breach.trade_id,
            )
        except ExchangeError as exc:
            log.error("watchdog.emergency_close_failed", trade_id=breach.trade_id, error=str(exc))
            async with self._uow() as uow:
                order = await uow.orders.get_by_client_id(
                    exchange_account_id=account_id, client_order_id=client_order_id
                )
                if order is not None:
                    order.status = OrderStatus.REJECTED
                    order.error_message = str(exc)[:2000]
            return

        async with self._uow() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=account_id, client_order_id=client_order_id
            )
            if order is not None:
                apply_ack(order, ack)
            trade = await uow.trades.get(breach.trade_id)
            if trade is not None and trade.exit_reason is None:
                trade.exit_reason = ExitReason.EMERGENCY

    async def _alert_only(self, breach: Breach) -> None:
        """Leave the position and say so, in the strongest terms available."""
        log.error(
            "watchdog.protection_failed",
            trade_id=breach.trade_id,
            symbol=breach.symbol,
            attempts=breach.attempts,
            notes=breach.notes,
        )
        async with self._uow() as uow:
            trade = await uow.trades.get(breach.trade_id)
            if trade is None:
                return
            trade.status = TradeStatus.PROTECTION_FAILED
            await uow.outbox.enqueue(
                kind=NotificationKind.PROTECTION_FAILED,
                payload={
                    "trade_id": breach.trade_id,
                    "symbol": breach.symbol,
                    "action": "alert_only",
                    "attempts": breach.attempts,
                    "notes": breach.notes,
                    "remaining_qty": str(trade.remaining_qty),
                },
                dedupe_key=f"unprotected:{breach.trade_id}",
                correlation_id=trade.correlation_id,
            )


__all__ = ["GRACE_SECONDS", "MAX_ATTEMPTS", "TICK_SECONDS", "Breach", "ProtectionWatchdog"]
