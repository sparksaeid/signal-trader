"""Agreeing with the venue about what is actually open.

Runs **before ingestion** at startup, blocking, and every thirty seconds
afterwards. No signal may be acted on until this has agreed with each exchange
about what already exists, because every limit the gates enforce -- how many
positions, how much notional, which slots are taken -- is computed from rows
that a crash may have left behind.

It is a three-way diff, and each arm answers a question the others cannot:

**Orders we are unsure about.** Anything in ``intent``, ``submitting`` or
``unknown`` is an unanswered question, and the client order id is the handle to
ask it with -- which is the entire reason the id is minted and committed before
the request is sent. The venue either has the order, in which case it is
applied like any other update, or has never heard of it, in which case it never
landed and the row settles as ``not_placed``. Retrying is not on the menu:
a blind retry after an ambiguous timeout is how one signal becomes two
positions.

**Positions the venue has and we do not.** Adopted, so that the exposure limits
count them and the owner can see them. Adopted deliberately *without* an
``initial_sl_price``, which is what tells the watchdog this is not a position it
placed and must not flatten -- somebody opened it in the venue's own app, and
closing it because we do not understand it is not a safety measure.

**Positions we have and the venue does not.** Closed out, with the exit priced
from ``fetch_my_trades`` rather than guessed -- once two sweeps in a row have
missed the position and a question about that one symbol agrees. This is the
arm the XT reference lacks entirely: its stop fires on the venue, the position
is gone, and its table says open for ever. A position that comes back after a
close-out anyway is recognised as the trade's own and reopened, not adopted.

**Orders of ours the venue is holding for a trade that no longer exists.**
Cancelled. Recognised by the ``sst-`` prefix, so an order the owner placed by
hand is never touched.

The sweep is per account and one account's failure does not stop the others.
A reconciliation that cannot complete is reported and retried on the next tick;
what it must never do is finish quietly having skipped an arm.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal

from src.config.logging import get_logger
from src.db.base import utcnow
from src.db.models.order import ExchangeOrder
from src.db.models.trade import PositionLeg, Trade
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    ACTIVE_TRADE_STATUSES,
    AuditActor,
    Environment,
    ExitReason,
    LegKind,
    LegStatus,
    NotificationKind,
    OrderPurpose,
    OrderStatus,
    OrderType,
    Side,
    TradeMode,
    TradeStatus,
)
from src.domain.money import ZERO
from src.exchanges.errors import ExchangeError
from src.exchanges.models import FillSnapshot, PositionSnapshot
from src.exchanges.port import ExchangeAdapter, is_ours, make_client_order_id, trade_id_of
from src.runtime.adapters import AdapterPool
from src.trading.bracket import BracketManager
from src.trading.daily import settle_day, settle_day_at
from src.trading.entries import closing_order_side
from src.trading.fills import CLOSING_PURPOSES, refresh
from src.trading.orders import sent
from src.trading.updates import OrderUpdates, UpdateResult

log = get_logger(__name__)

#: How often the sweep runs once the process is up. Thirty seconds is short
#: enough that a dropped WebSocket is a gap rather than a divergence, and long
#: enough that it is not a second polling loop.
INTERVAL_SECONDS = 30.0

#: Sweeps in a row that must miss a position before its trade is closed out.
#: It was one, and one is a single bad answer: on the client's demo account,
#: 2026-09-14, BingX's position list came back without an open BTC long during a
#: venue network fault. The trade was closed as reconciled, the owner was told
#: it had closed, and the next sweep adopted the same position as a stranger's --
#: which nothing manages.
MISSES_BEFORE_CLOSE = 2

#: How long after a close-out a position that reappears is still taken as the
#: trade's own rather than adopted.
REVIVE_WINDOW = dt.timedelta(hours=1)


@dataclass(slots=True)
class AccountReport:
    """What one account's sweep found and did."""

    account_id: int
    settled: list[str] = field(default_factory=list)
    never_placed: list[str] = field(default_factory=list)
    adopted: list[str] = field(default_factory=list)
    closed_out: list[int] = field(default_factory=list)
    revived: list[int] = field(default_factory=list)
    cancelled_orphans: list[str] = field(default_factory=list)
    resynced: list[int] = field(default_factory=list)
    error: str | None = None

    @property
    def clean(self) -> bool:
        """Nothing had to change, and nothing failed. The normal answer."""
        return self.error is None and not (
            self.settled
            or self.never_placed
            or self.adopted
            or self.closed_out
            or self.revived
            or self.cancelled_orphans
        )


@dataclass(slots=True)
class ReconcileReport:
    accounts: list[AccountReport] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return all(report.clean for report in self.accounts)

    @property
    def failures(self) -> list[AccountReport]:
        return [report for report in self.accounts if report.error is not None]


class Reconciler:
    """The three-way diff between our rows and the venue's truth."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        adapters: AdapterPool,
        updates: OrderUpdates,
        brackets: BracketManager,
    ) -> None:
        self._uow = uow_factory
        self._adapters = adapters
        self._updates = updates
        self._brackets = brackets
        #: Per account, how many sweeps in a row have missed each trade's
        #: position. In memory: a restart costs one sweep of delay, never a close.
        self._misses: dict[int, dict[int, int]] = {}

    # ------------------------------------------------------------------ api

    async def run_once(self) -> ReconcileReport:
        """Sweep every started account. Never raises; failures are in the report."""
        report = ReconcileReport()
        for account_id, adapter in self._adapters:
            try:
                report.accounts.append(await self.reconcile(account_id, adapter))
            except Exception as exc:
                log.exception("reconcile.account_failed", account_id=account_id)
                report.accounts.append(
                    AccountReport(account_id=account_id, error=f"{type(exc).__name__}: {exc}")
                )

        level = log.warning if not report.clean else log.info
        level(
            "reconcile.done",
            accounts=len(report.accounts),
            clean=report.clean,
            settled=sum(len(item.settled) for item in report.accounts),
            never_placed=sum(len(item.never_placed) for item in report.accounts),
            adopted=sum(len(item.adopted) for item in report.accounts),
            closed_out=sum(len(item.closed_out) for item in report.accounts),
            revived=sum(len(item.revived) for item in report.accounts),
            orphans_cancelled=sum(len(item.cancelled_orphans) for item in report.accounts),
            failures=[item.account_id for item in report.failures],
        )
        return report

    async def reconcile(self, account_id: int, adapter: ExchangeAdapter) -> AccountReport:
        """One account, all four arms, in the order that makes each one true.

        Orders first, because settling them is what makes the trade rows say
        what the venue already knows -- and the position arms both read those
        rows to decide what is missing.
        """
        report = AccountReport(account_id=account_id)
        await self._settle_orders(account_id, adapter, report)
        # Before positions: a take-profit or stop the broker executed is a
        # *deal*, and pricing it here is what lets the close be named and its
        # money recorded instead of a reconciled close with a zero P&L.
        await self._settle_deals(account_id, adapter, report)
        positions = await self._positions(adapter)
        await self._adopt_unknown(account_id, adapter, positions, report)
        await self._close_vanished(account_id, adapter, positions, report)
        await self._cancel_orphans(account_id, adapter, report)
        await self._resync_protection(account_id, report)
        return report

    # -------------------------------------------------------------- orders

    async def _settle_orders(
        self, account_id: int, adapter: ExchangeAdapter, report: AccountReport
    ) -> None:
        """Ask the venue about everything we have not settled."""
        async with self._uow.read_only() as uow:
            outstanding = [
                (
                    order.client_order_id,
                    order.symbol,
                    order.status,
                    order.exchange_order_id,
                    order.updated_at,
                )
                for order in await uow.orders.unsettled(exchange_account_id=account_id)
            ]

        now = utcnow()
        for client_order_id, symbol, status, exchange_order_id, updated_at in outstanding:
            try:
                if status is OrderStatus.INTENT:
                    # Committed but not sent yet. The executor owns this row,
                    # and asking the venue now gets "never heard of it" for an
                    # order that is about to be sent. On trade 53 (2026-12-08)
                    # that answer marked a live entry NOT_PLACED, cancelled the
                    # trade, and the fill arrived half a second later: a
                    # protected position with no active trade behind it.
                    continue
                if status is OrderStatus.SUBMITTING:
                    # In flight. Only a row this old is a crash remnant rather
                    # than a request being answered right now.
                    if updated_at is not None and updated_at >= now - STALE_SUBMITTING:
                        continue
                    await self._settle_uncertain(
                        account_id, adapter, client_order_id, symbol, report
                    )
                    continue
                if status is OrderStatus.UNKNOWN:
                    await self._settle_uncertain(
                        account_id, adapter, client_order_id, symbol, report
                    )
                    continue
                try:
                    snapshot = await adapter.fetch_order(
                        symbol,
                        client_order_id=client_order_id,
                        exchange_order_id=exchange_order_id,
                    )
                except ExchangeError as exc:
                    log.warning(
                        "reconcile.fetch_failed",
                        account_id=account_id,
                        client_order_id=client_order_id,
                        error=str(exc),
                    )
                    continue
                result = await self._updates.on_order(account_id, snapshot)
                if result.changed:
                    report.settled.append(client_order_id)
            except Exception:
                # One order whose rows cannot be applied is a question for the
                # next sweep, not a reason the account stops reconciling.
                log.exception(
                    "reconcile.order_failed", account_id=account_id, client_order_id=client_order_id
                )
                continue

    async def _settle_uncertain(
        self,
        account_id: int,
        adapter: ExchangeAdapter,
        client_order_id: str,
        symbol: str,
        report: AccountReport,
    ) -> None:
        """An order whose fate we do not know. Ask by *our* id, and accept "no".

        ``find_order_by_client_id`` returns ``None`` for "the venue never saw
        it", which is an answer here and an error in ``fetch_order``. On a venue
        that cannot look an order up by client id -- BingX cannot -- this sweeps
        the order lists, so it is expensive and is called once per uncertain
        order rather than on a timer.
        """
        try:
            snapshot = await adapter.find_order_by_client_id(symbol, client_order_id)
        except ExchangeError as exc:
            log.warning(
                "reconcile.lookup_failed",
                account_id=account_id,
                client_order_id=client_order_id,
                error=str(exc),
            )
            return

        if snapshot is not None:
            result = await self._updates.on_order(account_id, snapshot)
            if result.changed:
                report.settled.append(client_order_id)
            return

        # The venue has never heard of it, so it never landed. Settling it as
        # `not_placed` is the whole payoff of committing the id first: without
        # one, this order would be a permanent unknown.
        async with self._uow() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=account_id, client_order_id=client_order_id
            )
            if order is None or order.status.is_terminal:  # pragma: no cover
                return
            order.status = OrderStatus.NOT_PLACED
            order.closed_at = utcnow()
            order.error_message = "the venue has no record of this order"
            await refresh(uow, int(order.trade_id))
        report.never_placed.append(client_order_id)
        log.info("reconcile.never_placed", account_id=account_id, client_order_id=client_order_id)

    # ------------------------------------------------------------ positions

    async def _positions(self, adapter: ExchangeAdapter) -> list[PositionSnapshot]:
        try:
            return [position for position in await adapter.fetch_positions() if position.is_open]
        except ExchangeError as exc:
            log.warning("reconcile.positions_failed", venue=adapter.code, error=str(exc))
            raise

    async def _adopt_unknown(
        self,
        account_id: int,
        adapter: ExchangeAdapter,
        positions: list[PositionSnapshot],
        report: AccountReport,
    ) -> None:
        """A position on the venue that no row of ours claims.

        Adopted rather than ignored, because the exposure limits are counted
        from rows: a position nobody counted is margin the risk engine believes
        is free. Adopted rather than managed, because we did not open it -- no
        ``initial_sl_price``, which is precisely how the watchdog knows to leave
        it alone.
        """
        async with self._uow.read_only() as uow:
            active = list(await uow.trades.get_active_for_account(account_id))
            # Tickets already claimed by *any* trade, including one closed a
            # second ago. A close request is written before the venue fills it;
            # a sweep in that window still sees the position, and adopting it
            # created a duplicate trade from the same ticket (trade 46 after 45).
            claimed_tickets = {
                trade.exchange_position_id
                for trade in active
                if trade.exchange_position_id is not None
            } | await uow.trades.position_tickets(account_id)
            # A venue that does not report position tickets can only claim the
            # slot. A ticket-aware venue uses the ticket, so a parallel stranger
            # on the same symbol/side is still adopted rather than hidden.
            claimed_slots = {(trade.symbol, trade.side) for trade in active}
            account = await uow.accounts.get(account_id)
            environment = account.environment if account is not None else Environment.PAPER

        for position in positions:
            if position.ticket is None:
                if (position.symbol, position.side) in claimed_slots:
                    continue
            elif position.ticket in claimed_tickets:
                # The ticket belongs to a trade row. If that trade was
                # cancelled before the venue confirmed the entry, the fill may
                # still have landed: reopen it rather than leave a live
                # position behind a terminal row (trade 53, 2026-12-08).
                if await self._revive_late_fill(account_id, position, report):
                    continue
                continue
            try:
                adopted = await self._revive(account_id, position, report)
            except Exception:
                log.exception(
                    "reconcile.adopt_failed", account_id=account_id, symbol=position.symbol
                )
                continue
            if adopted:
                continue
            async with self._uow() as uow:
                trade = uow.trades.add(
                    Trade(
                        exchange_account_id=account_id,
                        symbol=position.symbol,
                        exchange_symbol=position.symbol,
                        exchange_position_id=position.ticket,
                        side=position.side,
                        mode=(
                            TradeMode.LIVE if environment is Environment.LIVE else TradeMode.PAPER
                        ),
                        status=TradeStatus.OPEN,
                        leverage=max(1, position.leverage or 1),
                        filled_qty=position.contracts,
                        avg_entry_price=position.entry_price,
                        planned_qty=position.contracts,
                        planned_notional_usd=position.notional,
                        # The venue's stop is real; keep it visible to the owner
                        # and the watchdog. `initial_sl_price` stays unset because
                        # that is the marker for "we opened this and manage it";
                        # an adopted stranger is not silently promoted.
                        sl_price=position.stop_loss,
                        sl_confirmed=position.stop_loss is not None,
                        opened_at=utcnow(),
                        notes="adopted by the reconciler; not opened by this system",
                    )
                )
                await uow.flush()
                await uow.audit.record(
                    actor=AuditActor.RECONCILER,
                    action="trade.adopted",
                    entity_type="trade",
                    entity_id=trade.id,
                    after={
                        "symbol": position.symbol,
                        "side": position.side.value,
                        "contracts": str(position.contracts),
                    },
                )
                await uow.outbox.enqueue(
                    kind=NotificationKind.SYSTEM_ERROR,
                    payload={
                        "kind": "adopted_position",
                        "trade_id": trade.id,
                        "symbol": position.symbol,
                        "side": position.side.value,
                        "contracts": str(position.contracts),
                    },
                    # Per trade, not per slot. The row already stops a second
                    # adoption of the same position; a key on the slot also
                    # silenced every later stranger on it, for ever.
                    dedupe_key=f"adopted:{trade.id}",
                )
            report.adopted.append(f"{position.symbol}/{position.side.value}")
            log.warning(
                "reconcile.adopted",
                account_id=account_id,
                symbol=position.symbol,
                side=position.side.value,
                contracts=str(position.contracts),
            )

    async def _reopen_cancelled_entry(self, trade_id: int) -> bool:
        """Undo a cancellation that raced a fill the venue had already made.

        The deals for the position ticket are the proof the position existed;
        the row says cancelled with nothing closed. Reopening is the only
        truthful state, and the owner was never told a position opened.
        """
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if (
                trade is None
                or trade.status is not TradeStatus.CANCELLED
                or trade.closed_qty != ZERO
                or trade.filled_qty <= ZERO
            ):
                return False
            trade.status = TradeStatus.OPEN
            trade.closed_at = None
            trade.exit_reason = None
            trade.notes = _append_note(
                trade.notes,
                "reopened by the reconciler: the cancelled entry had already filled",
            )
            await uow.outbox.release_dedupe_key(f"cancelled:{trade_id}", suffix="revoked:late-fill")
            await uow.audit.record(
                actor=AuditActor.RECONCILER,
                action="trade.reopened",
                entity_type="trade",
                entity_id=trade_id,
                after={
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "contracts": str(trade.filled_qty),
                    "reason": "late entry fill",
                },
                correlation_id=trade.correlation_id,
            )
            await uow.outbox.enqueue(
                kind=NotificationKind.SYSTEM_ERROR,
                payload={
                    "kind": "late_entry_fill",
                    "trade_id": trade_id,
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "contracts": str(trade.filled_qty),
                    "entry": str(trade.avg_entry_price),
                },
                dedupe_key=f"late_fill:{trade_id}",
                correlation_id=trade.correlation_id,
            )
        log.warning("reconcile.late_entry_fill", trade_id=trade_id)
        return True

    async def _revive_late_fill(
        self,
        account_id: int,
        position: PositionSnapshot,
        report: AccountReport,
    ) -> bool:
        """A cancelled entry that the venue had already filled.

        The reconciler once treated an in-flight ``intent`` as an order the
        venue had never seen, marked it ``not_placed`` and cancelled the trade.
        The fill then arrived half a second later: the position is open and
        protected, but the row says cancelled, so the watchdog and the ladder
        ignore it. The only truthful repair is to reopen the trade it belongs
        to -- and to say so, because the owner was never told a position
        opened.
        """
        if position.ticket is None:
            return False
        async with self._uow() as uow:
            trade = await uow.trades.by_position_ticket(account_id, position.ticket)
            if (
                trade is None
                or trade.status is not TradeStatus.CANCELLED
                or trade.closed_qty != ZERO
                or trade.initial_sl_price is None
                or position.entry_price is None
                or trade.avg_entry_price != position.entry_price
                or position.contracts > trade.filled_qty
            ):
                return False
            trade_id = int(trade.id)
            trade.status = TradeStatus.OPEN
            trade.closed_at = None
            trade.exit_reason = None
            trade.notes = _append_note(
                trade.notes,
                "reopened by the reconciler: the cancelled entry had already filled",
            )
            await uow.outbox.release_dedupe_key(f"cancelled:{trade_id}", suffix="revoked:late-fill")
            await uow.audit.record(
                actor=AuditActor.RECONCILER,
                action="trade.reopened",
                entity_type="trade",
                entity_id=trade_id,
                after={
                    "symbol": position.symbol,
                    "side": position.side.value,
                    "contracts": str(position.contracts),
                    "reason": "late entry fill",
                },
                correlation_id=trade.correlation_id,
            )
            await uow.outbox.enqueue(
                kind=NotificationKind.SYSTEM_ERROR,
                payload={
                    "kind": "late_entry_fill",
                    "trade_id": trade_id,
                    "symbol": position.symbol,
                    "side": position.side.value,
                    "contracts": str(position.contracts),
                    "entry": str(position.entry_price),
                },
                dedupe_key=f"late_fill:{trade_id}",
                correlation_id=trade.correlation_id,
            )
        report.revived.append(trade_id)
        log.warning(
            "reconcile.late_entry_fill",
            account_id=account_id,
            trade_id=trade_id,
            symbol=position.symbol,
        )
        return True

    async def _revive(
        self, account_id: int, position: PositionSnapshot, report: AccountReport
    ) -> bool:
        """A position we closed out as vanished, back on the venue: it was ours.

        Recognised by its slot, its average entry, and a size no larger than
        the trade filled, within :data:`REVIVE_WINDOW` of the close-out -- a
        position somebody opens afresh by hand has an entry of its own. Reopened
        rather than adopted, so the watchdog and the bracket go on managing it,
        and the day it was counted as closed on is summed again without it.
        """
        async with self._uow() as uow:
            trade = await uow.trades.last_reconciled_close(
                exchange_account_id=account_id,
                symbol=position.symbol,
                side=position.side,
                since=utcnow() - REVIVE_WINDOW,
            )
            if (
                trade is None
                or trade.closed_at is None
                # Only a trade this system opened. An adopted stranger that comes
                # back is adopted again, and says so.
                or trade.initial_sl_price is None
                or position.entry_price is None
                or trade.avg_entry_price != position.entry_price
                or position.contracts > trade.filled_qty
            ):
                return False
            trade_id, closed_at = int(trade.id), trade.closed_at
            trade.status = TradeStatus.OPEN
            if position.ticket and trade.exchange_position_id is None:
                trade.exchange_position_id = position.ticket
            trade.closed_qty = trade.filled_qty - position.contracts
            trade.closed_at = None
            trade.exit_reason = None
            trade.notes = _append_note(
                trade.notes, "reopened by the reconciler: the venue still holds the position"
            )
            await settle_day_at(uow, exchange_account_id=account_id, moment=closed_at)
            # The false "closed" message spent the key the real one will need.
            await uow.outbox.release_dedupe_key(
                f"closed:{trade_id}", suffix=f"revoked:{closed_at.isoformat()}"
            )
            await uow.audit.record(
                actor=AuditActor.RECONCILER,
                action="trade.reopened",
                entity_type="trade",
                entity_id=trade_id,
                after={
                    "symbol": position.symbol,
                    "side": position.side.value,
                    "contracts": str(position.contracts),
                },
                correlation_id=trade.correlation_id,
            )
            await uow.outbox.enqueue(
                kind=NotificationKind.SYSTEM_ERROR,
                payload={
                    "kind": "revived_position",
                    "trade_id": trade_id,
                    "symbol": position.symbol,
                    "side": position.side.value,
                    "contracts": str(position.contracts),
                },
                dedupe_key=f"revived:{trade_id}:{closed_at.isoformat()}",
                correlation_id=trade.correlation_id,
            )
        report.revived.append(trade_id)
        log.warning(
            "reconcile.revived",
            account_id=account_id,
            trade_id=trade_id,
            symbol=position.symbol,
            contracts=str(position.contracts),
        )
        return True

    async def _close_vanished(
        self,
        account_id: int,
        adapter: ExchangeAdapter,
        positions: list[PositionSnapshot],
        report: AccountReport,
    ) -> None:
        """A row that says open against a venue that says flat.

        The stop fired, or a target did, or somebody closed it by hand -- while
        we were not listening. The exit is priced from ``fetch_my_trades``
        rather than assumed, because the venue is the one holding the money.

        **What is skipped is a trade still waiting on an entry**, not a trade
        with nothing filled. Those are different, and the difference matters:
        a resting entry belongs to the expiry sweep, which owns deadlines, while
        anything else the venue does not have is over whatever our quantity
        column says. The first version filtered on ``filled_qty > 0`` and left
        a whole class of trade unsettleable -- an adopted position has no entry
        orders, so a recomputation can never move it out of an active status
        either, and it would have held its slot for ever.
        """
        on_venue_tickets = {
            position.ticket for position in positions if position.ticket is not None
        }
        on_venue_slots = {(position.symbol, position.side) for position in positions}

        async with self._uow.read_only() as uow:
            candidates: list[tuple[int, str, Side, dt.datetime | None, str | None]] = []
            for row in await uow.trades.get_active_for_account(account_id):
                if row.filled_qty <= ZERO:
                    # Nothing was ever bought, so a flat venue says nothing about
                    # it. **This is a race the executor loses otherwise:** the
                    # entry row is written, then submitted, and only acknowledged
                    # a second later -- and a pass landing in that second found a
                    # trade with no "sent" entry and no position, and closed it
                    # as reconciled. The venue then held a resting limit order
                    # for a trade the books called closed, which no sweep would
                    # ever cancel and nothing would manage if it filled. On the
                    # client's demo account, 2026-09-14, with a false "position
                    # closed" sent to the owner. An entry that never fills is
                    # the expiry sweep's; one that is refused settles itself.
                    continue
                entries = [
                    order
                    for order in await uow.orders.for_trade(int(row.id))
                    if order.purpose is OrderPurpose.ENTRY
                ]
                if any(not order.status.is_terminal for order in entries):
                    continue  # an entry still working -- or still being sent; the expiry sweep owns it
                candidates.append(
                    (
                        int(row.id),
                        row.symbol,
                        row.side,
                        row.opened_at,
                        row.exchange_position_id,
                    )
                )

        misses = self._misses.setdefault(account_id, {})
        venue_ticketed = bool(on_venue_tickets)
        missing = {
            trade_id
            for trade_id, symbol, side, _, position_id in candidates
            if (
                position_id not in on_venue_tickets
                if position_id is not None and venue_ticketed
                else (symbol, side) not in on_venue_slots
            )
        }
        for trade_id in [known for known in misses if known not in missing]:
            # Seen again, or no longer ours to decide: the count starts over.
            del misses[trade_id]

        for trade_id, symbol, side, opened_at, position_id in candidates:
            if trade_id not in missing:
                continue
            try:
                await self._close_candidate(
                    account_id, adapter, trade_id, symbol, side, opened_at, position_id
                )
            except Exception:
                # One unreadable trade must not take the account's sweep down:
                # its own repair rolls back with it, and the next sweep asks
                # again. The sweep that died whole, on one poisoned leg, is how
                # three of the client's positions sat wedged for days (2026-10).
                log.exception(
                    "reconcile.candidate_failed", account_id=account_id, trade_id=trade_id
                )
                continue
            if trade_id in self._misses.get(account_id, {}):
                continue
            if await self._trade_closed(trade_id):
                report.closed_out.append(trade_id)

    async def _close_candidate(
        self,
        account_id: int,
        adapter: ExchangeAdapter,
        trade_id: int,
        symbol: str,
        side: Side,
        opened_at: dt.datetime | None,
        position_id: str | None = None,
    ) -> None:
        """One vanished-position candidate, start to finish."""
        misses = self._misses.setdefault(account_id, {})
        await self._ingest_recent_fills(account_id, adapter, symbol, opened_at)
        booked = await self._book_venue_exits(
            account_id, adapter, trade_id, symbol, side, opened_at
        )
        async with self._uow() as uow:
            found = await refresh(uow, trade_id)
            trade = await uow.trades.get(trade_id)
            if trade is None or found is None:  # pragma: no cover
                return
            explained = trade.status is TradeStatus.CLOSED
        if booked is not None and explained:
            # The same consequences a stream event would have had: the
            # stop or close announced, the ladder taken off the venue.
            await self._updates.react(
                UpdateResult(
                    trade_id=trade_id,
                    status=TradeStatus.CLOSED,
                    purpose=booked,
                    changed=True,
                    filled_more=True,
                )
            )
        if explained:
            # The fills explained it: a target or the stop. Nothing more to
            # decide, and the exit reason came from the orders.
            misses.pop(trade_id, None)
            return

        # Nothing of ours explains it, so it rests on the venue's word that
        # the position is gone -- and one answer is not enough of that.
        misses[trade_id] = misses.get(trade_id, 0) + 1
        if misses[trade_id] < MISSES_BEFORE_CLOSE:
            log.warning(
                "reconcile.position_unseen",
                account_id=account_id,
                trade_id=trade_id,
                symbol=symbol,
                misses=misses[trade_id],
            )
            return
        held = await self._still_held(adapter, symbol, side, position_id)
        if held is None:
            return  # could not ask; the count stands and the next sweep asks again
        if held:
            del misses[trade_id]
            log.warning(
                "reconcile.position_list_disagreed",
                account_id=account_id,
                trade_id=trade_id,
                symbol=symbol,
            )
            return
        del misses[trade_id]

        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None or trade.status not in ACTIVE_TRADE_STATUSES:  # pragma: no cover
                return

            # The venue is flat and our orders do not account for it. That is
            # a real divergence and the honest label for it is `reconciled`,
            # never a guess at which leg did it.
            trade.closed_qty = trade.filled_qty
            trade.status = TradeStatus.CLOSED
            trade.closed_at = trade.closed_at or utcnow()
            trade.exit_reason = trade.exit_reason or ExitReason.RECONCILED
            trade.notes = _append_note(
                trade.notes, "closed by the reconciler: the venue holds no such position"
            )
            await settle_day(uow, trade)
            await uow.audit.record(
                actor=AuditActor.RECONCILER,
                action="trade.closed_out",
                entity_type="trade",
                entity_id=trade_id,
                after={"symbol": symbol, "side": side.value},
                correlation_id=trade.correlation_id,
            )
            balances = await uow.accounts.latest_balances()
            balance = balances.get(account_id)
            await uow.outbox.enqueue(
                kind=NotificationKind.POSITION_CLOSED,
                payload={
                    "trade_id": trade_id,
                    "symbol": symbol,
                    "side": side.value,
                    "exit_reason": trade.exit_reason.value,
                    "realized_pnl": str(trade.realized_pnl),
                    "currency": balance.asset if balance is not None else "USDT",
                    "reconciled": True,
                },
                dedupe_key=f"closed:{trade_id}",
                correlation_id=trade.correlation_id,
            )
        log.warning("reconcile.closed_out", account_id=account_id, trade_id=trade_id, symbol=symbol)

    async def _trade_closed(self, trade_id: int) -> bool:
        """Whether a candidate this sweep touched ended the sweep CLOSED.

        Read-only, its own transaction: the bookkeeping above ran in its own
        blocks, so the verdict is read back rather than carried through an
        exception path.
        """
        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            return trade is not None and trade.status is TradeStatus.CLOSED

    # ------------------------------------------------------------------ deals

    async def _settle_deals(
        self, account_id: int, adapter: ExchangeAdapter, report: AccountReport
    ) -> None:
        """Price the closes the venue made, and repair a reconciled one.

        **MT5 has no fill stream.** A take-profit attached to the position, or a
        stop, executes as a deal; the only record of its price, profit, fee and
        reason is ``history_deals_get``. Without this pass the position simply
        vanished and the close was booked as ``reconciled`` with a zero P&L --
        trade 41 took its +10.17 target on 2026-12-08 and was reported as
        "settled against the exchange, 0".

        **Our own closes need it too.** A close order row carries quantity and
        price, not contract size, so the formula P&L on 0.05 EURUSD lots was
        ``-0.0000046`` where the venue made ``-0.46``. The deal carries the
        venue's own number, so it is trusted over our arithmetic.

        Two days is the window: the pass runs every reconcile tick, and a trade
        older than that has already been priced by an earlier pass or by the
        vanished-position arm.
        """
        if adapter.code != "mt5":
            return
        since = utcnow() - dt.timedelta(days=2)
        try:
            fills = await adapter.fetch_my_trades(None, since=since)
        except ExchangeError as exc:
            log.warning("reconcile.deals_failed", account_id=account_id, error=str(exc))
            return

        by_position: dict[str, list[FillSnapshot]] = {}
        for fill in fills:
            if fill.position_id is None:
                continue
            by_position.setdefault(fill.position_id, []).append(fill)

        for position_id, group in by_position.items():
            async with self._uow.read_only() as uow:
                trade = await uow.trades.by_position_ticket(account_id, position_id)
                if trade is None:
                    continue
                trade_id, symbol, side = int(trade.id), trade.symbol, trade.side
                opened_at, status = trade.opened_at, trade.status
            if status is TradeStatus.CANCELLED:
                # The entry filled after the cancel -- and the deals may also
                # already contain its close at the venue (trade 53's target hit
                # while the row still said cancelled). Reopen first so the
                # ordinary booking and close path can price what happened.
                if not await self._reopen_cancelled_entry(trade_id):
                    continue
                status = TradeStatus.OPEN
            if status not in ACTIVE_TRADE_STATUSES and status is not TradeStatus.CLOSED:
                continue
            try:
                booked = await self._book_venue_exits(
                    account_id,
                    adapter,
                    trade_id,
                    symbol,
                    side,
                    opened_at,
                    fills=group,
                    closed_ok=True,
                )
            except Exception:
                # One unreadable deal must not take the account's sweep down;
                # its own repair rolls back and the next tick asks again.
                log.exception("reconcile.deal_failed", account_id=account_id, trade_id=trade_id)
                continue
            await self._settle_deal_trade(trade_id, booked, report)

    async def _settle_deal_trade(
        self, trade_id: int, booked: OrderPurpose | None, report: AccountReport
    ) -> None:
        """Apply the deals to one trade and announce what changed.

        A trade the deals just closed is announced through the ordinary
        ``OrderUpdates`` path -- that is what carries the target/stop message and
        cancels the ladder. A trade that was already closed keeps that message
        (its dedupe key is spent), so a correction is sent instead when the
        reason or the money changed materially.
        """
        before_status = found_targets = None
        after_status = None
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:
                return
            before_status = trade.status
            was_reconciled = trade.exit_reason is ExitReason.RECONCILED
            pnl_before = trade.realized_pnl
            if was_reconciled:
                # Let the recomputation name the close from the rows we now
                # have: ``apply`` only writes an exit reason when it is empty.
                trade.exit_reason = None
            found = await refresh(uow, trade_id)
            trade = await uow.trades.get(trade_id)
            if trade is None:
                return
            found_targets = found.filled_targets if found is not None else ()
            after_status = trade.status
            if before_status in ACTIVE_TRADE_STATUSES and after_status is TradeStatus.CLOSED:
                report.closed_out.append(trade_id)
            money_moved = abs(trade.realized_pnl - pnl_before) >= Decimal("0.01")
            if (
                before_status is TradeStatus.CLOSED
                and after_status is TradeStatus.CLOSED
                and trade.closed_at is not None
                and trade.closed_at >= utcnow() - dt.timedelta(days=2)
            ):
                balances = await uow.accounts.latest_balances()
                balance = balances.get(int(trade.exchange_account_id))
                payload = {
                    "trade_id": trade_id,
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "qty": str(trade.filled_qty),
                    "avg_entry": str(trade.avg_entry_price),
                    "realized_pnl": str(trade.realized_pnl),
                    "fees": str(trade.fees_paid),
                    "currency": balance.asset if balance is not None else "USDT",
                    "exit_reason": trade.exit_reason.value if trade.exit_reason else None,
                }
                announced = await uow.outbox.has_dedupe_key(f"closed:{trade_id}")
                revised_sent = await uow.outbox.has_dedupe_key(f"closed-revised:{trade_id}")
                # A full close from the Mini App on MT5 has no stream event to
                # announce it, and the ordinary close path instead waits for
                # one; the deal report is the first moment such a trade is
                # priced. If it is minutes old and nobody has been told, send
                # the ordinary message -- not a "correction" to a message the
                # owner never received.
                if (
                    not announced
                    and not revised_sent
                    and trade.closed_at >= utcnow() - dt.timedelta(minutes=5)
                ):
                    await uow.outbox.enqueue(
                        kind=NotificationKind.POSITION_CLOSED,
                        payload=payload,
                        dedupe_key=f"closed:{trade_id}",
                        correlation_id=trade.correlation_id,
                    )
                elif (was_reconciled or money_moved) and not revised_sent:
                    payload["revised"] = True
                    await uow.outbox.enqueue(
                        kind=NotificationKind.POSITION_CLOSED,
                        payload=payload,
                        dedupe_key=f"closed-revised:{trade_id}",
                        correlation_id=trade.correlation_id,
                    )
        if before_status in ACTIVE_TRADE_STATUSES and (
            booked is not None or found_targets or after_status is not before_status
        ):
            # The same consequences a stream event would have had: the target
            # or stop announced, the ladder taken off the venue.
            await self._updates.react(
                UpdateResult(
                    trade_id=trade_id,
                    status=after_status,
                    purpose=booked,
                    changed=True,
                    filled_more=True,
                    filled_targets=found_targets or (),
                )
            )

    async def _ingest_recent_fills(
        self,
        account_id: int,
        adapter: ExchangeAdapter,
        symbol: str,
        since: dt.datetime | None,
    ) -> None:
        """Pull this symbol's executions so the close is priced, not guessed."""
        try:
            fills = await adapter.fetch_my_trades(symbol, since=since)
        except ExchangeError as exc:
            log.warning(
                "reconcile.fills_failed", account_id=account_id, symbol=symbol, error=str(exc)
            )
            return
        for fill in fills:
            await self._updates.on_fill(account_id, fill)

    async def _book_venue_exits(
        self,
        account_id: int,
        adapter: ExchangeAdapter,
        trade_id: int,
        symbol: str,
        side: Side,
        opened_at: dt.datetime | None,
        *,
        fills: Sequence[FillSnapshot] | None = None,
        closed_ok: bool = False,
    ) -> OrderPurpose | None:
        """Write down the venue's own closing executions that no row explains.

        **Why this exists.** The stop the venue attaches to an entry order is a
        separate order on BingX with no client id of ours, and it sits at the
        same price as the stop we place. When the market reaches it, whichever
        fires first closes the position and the venue cancels the other -- so
        about half the time the stop that fired is one we have no row for. The
        owner closing a position in the venue's app is the same shape. Either
        way the trade was then closed "by reconciliation" with a P&L of zero:
        trades 26 and 51, stopped out on 2026-09-15 for about -499 and -481.

        The executions are the venue's record of what happened, so they become
        order rows -- a filled stop, target or close, carrying the venue's
        order id, price, quantity and fee -- and the trade is recomputed from
        its rows like any other close. Only the quantity our rows do not
        already account for is booked, a venue order another trade owns is left
        alone, and an order we already have a row for is updated rather than
        duplicated.

        Returns the purpose of what was booked, or ``None`` when nothing was.
        """
        since = (opened_at - VENUE_FILL_SLACK) if opened_at is not None else None
        if fills is None:
            try:
                fills = await adapter.fetch_my_trades(symbol, since=since)
            except ExchangeError as exc:
                log.warning("reconcile.venue_fills_failed", trade_id=trade_id, error=str(exc))
                return None

        closing = closing_order_side(side)
        booked: OrderPurpose | None = None
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:
                return None
            if trade.status not in ACTIVE_TRADE_STATUSES and not (
                closed_ok and trade.status is TradeStatus.CLOSED
            ):
                return None
            orders = list(await uow.orders.for_trade(trade_id))
            legs = list(await uow.trades.legs(trade_id))
            ours = {order.exchange_order_id: order for order in orders if order.exchange_order_id}
            entry_ids = {
                order.exchange_order_id
                for order in orders
                if order.purpose is OrderPurpose.ENTRY and order.exchange_order_id
            }
            ticket = str(trade.exchange_position_id) if trade.exchange_position_id else None

            def this_position(fill: FillSnapshot) -> bool:
                """Whether a venue execution belongs to this trade.

                The ticket is authoritative when both sides have one. Symbol and
                side are not enough: the same symbol can be traded twice in a
                day, and the second trade's stop must not price the first.
                """
                if ticket is None or fill.position_id is None:
                    return True
                return str(fill.position_id) == ticket

            # Nothing can close this position before it was opened. The venue's
            # own time of our first entry execution is the exact bound; the
            # recorded open is when we *learned* of it, so it only bounds with
            # some slack -- and a previous trade on the same symbol, stopped a
            # minute earlier by an order we never had a row for, must not be
            # read as this one's exit.
            entered = [
                fill.timestamp
                for fill in fills
                if fill.exchange_order_id in entry_ids and fill.timestamp is not None
            ]
            start = min(entered) if entered else since
            groups: dict[str, list[FillSnapshot]] = {}
            for fill in sorted(fills, key=_fill_time):
                if fill.side is not closing or fill.exchange_order_id is None:
                    continue
                if fill.exchange_order_id in entry_ids:
                    continue
                if not this_position(fill):
                    continue
                if fill.position_side is not None and fill.position_side is not side:
                    continue
                if start is not None and fill.timestamp is not None and fill.timestamp < start:
                    continue
                groups.setdefault(fill.exchange_order_id, []).append(fill)

            # No early return when ``groups`` is empty: the entry and our own
            # close still have deals, and their price, fee and P&L are the
            # venue's numbers. Missing them was why a 0.05-lot close made
            # -0.0000046 on paper.
            elsewhere = {
                order.exchange_order_id
                for order in await uow.orders.by_exchange_ids(
                    exchange_account_id=account_id, exchange_order_ids=list(groups)
                )
                if int(order.trade_id) != trade_id
            }
            explained = sum(
                (order.filled for order in orders if order.purpose in CLOSING_PURPOSES), ZERO
            )
            unexplained = trade.filled_qty - explained
            stop_leg = next(
                (leg for leg in legs if leg.kind is LegKind.SL and leg.leg_index == 1),
                None,
            )

            created: dict[str, ExchangeOrder] = {}
            for order_id, pieces in groups.items():
                if unexplained <= ZERO:
                    break
                if order_id in elsewhere:
                    continue
                qty = sum((piece.amount for piece in pieces), ZERO)
                if qty <= ZERO:
                    continue
                average = sum((piece.price * piece.amount for piece in pieces), ZERO) / qty
                fee = sum((piece.fee or ZERO for piece in pieces), ZERO)
                row = ours.get(order_id)
                if row is not None:
                    reached = min(qty, row.amount)
                    if row.purpose not in CLOSING_PURPOSES or row.filled >= reached:
                        continue
                    take = min(reached - row.filled, unexplained)
                    row.filled = row.filled + take
                    row.avg_fill_price = average
                    row.fee = fee
                    row.status = (
                        OrderStatus.FILLED
                        if row.filled >= row.amount
                        else OrderStatus.PARTIALLY_FILLED
                    )
                    row.closed_at = row.closed_at or pieces[-1].timestamp or utcnow()
                    unexplained -= take
                    booked = booked or row.purpose
                    continue

                take = min(qty, unexplained)
                purpose = _exit_purpose(trade, pieces[0], average)
                leg_id = None
                if purpose is OrderPurpose.SL and stop_leg is not None:
                    leg_id = stop_leg.id
                elif purpose is OrderPurpose.TP:
                    tp_leg = _match_tp_leg(legs, average)
                    leg_id = tp_leg.id if tp_leg is not None else None
                row = ExchangeOrder(
                    trade_id=trade_id,
                    position_leg_id=leg_id,
                    exchange_account_id=account_id,
                    client_order_id=make_client_order_id(
                        trade_id=trade_id, purpose=purpose, leg=9, nonce=order_id[-8:]
                    ),
                    exchange_order_id=order_id,
                    symbol=symbol,
                    purpose=purpose,
                    order_type=_EXIT_ORDER_TYPE[purpose],
                    side=closing,
                    reduce_only=True,
                    amount=take,
                    filled=take,
                    avg_fill_price=average,
                    fee=fee,
                    fee_currency=pieces[0].fee_currency,
                    status=OrderStatus.FILLED,
                    placed_at=pieces[0].timestamp,
                    closed_at=pieces[-1].timestamp or utcnow(),
                    request_payload={
                        "source": "venue",
                        "detail": (
                            "closed on the venue by an order with no client id of ours: "
                            "the stop attached to the entry, or a close made in the "
                            "venue app"
                        ),
                    },
                )
                uow.orders.add(row)
                created[order_id] = row
                unexplained -= take
                booked = booked or purpose

            if booked is not None:
                # The new rows need their ids before a fill can point at them.
                await uow.flush()
                trade.notes = _append_note(trade.notes, "exit priced from the venue's executions")

            # The venue's own executions, stored with their own profit and fee.
            # ``recompute`` then uses those numbers instead of arithmetic that
            # does not know a contract's size. ``ingest`` dedupes on the venue's
            # trade id, so asking again every thirty seconds is a no-op.
            for fill in fills:
                if not this_position(fill):
                    continue
                order = ours.get(fill.exchange_order_id or "") or created.get(
                    fill.exchange_order_id or ""
                )
                if order is None:
                    continue
                await uow.fills.ingest(
                    exchange_account_id=account_id,
                    exchange_order_id_fk=order.id,
                    trade_id=trade_id,
                    exchange_trade_id=fill.exchange_trade_id,
                    symbol=fill.symbol,
                    price=fill.price,
                    qty=fill.amount,
                    fee=fill.fee,
                    fee_currency=fill.fee_currency,
                    is_maker=fill.is_maker,
                    realized_pnl=fill.realized_pnl,
                    traded_at=fill.timestamp,
                )
        if booked is not None:
            log.warning(
                "reconcile.venue_exit_booked",
                account_id=account_id,
                trade_id=trade_id,
                symbol=symbol,
                purpose=booked.value,
            )
        return booked

    async def rebook(self, trade_id: int) -> OrderPurpose | None:
        """Price a trade that was already closed as ``reconciled`` for nothing.

        For the rows written before :meth:`_book_venue_exits` existed -- trades
        26 and 51 on the client's account. Same booking, then the trade is
        recomputed with its exit reason cleared so the rows can name it, and
        its day is re-summed. Safe to repeat: a second run finds the venue's
        orders already on the trade and books nothing.
        """
        async with self._uow.read_only() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None or trade.status is not TradeStatus.CLOSED:
                return None
            if trade.exit_reason is not ExitReason.RECONCILED:
                return None
            account_id, symbol, side = int(trade.exchange_account_id), trade.symbol, trade.side
            opened_at = trade.opened_at
        adapter = self._adapters.find(account_id)
        if adapter is None:
            return None
        booked = await self._book_venue_exits(
            account_id, adapter, trade_id, symbol, side, opened_at, closed_ok=True
        )
        if booked is None:
            return None
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover
                return None
            trade.exit_reason = None
            await refresh(uow, trade_id)
            await settle_day(uow, trade)
        log.warning("reconcile.rebooked", trade_id=trade_id, purpose=booked.value)
        return booked

    async def _still_held(
        self,
        adapter: ExchangeAdapter,
        symbol: str,
        side: Side,
        position_id: str | None = None,
    ) -> bool | None:
        """Ask about this one symbol before believing its position is gone.

        ``None`` when the question fails. A failure is not an answer, and closing
        a live position in the books is the expensive mistake: the count stands
        and the next sweep asks again.
        """
        try:
            positions = await adapter.fetch_positions([symbol], fresh=True)
        except ExchangeError as exc:
            log.warning("reconcile.recheck_failed", symbol=symbol, error=str(exc))
            return None
        if position_id is not None and any(position.ticket for position in positions):
            return any(
                position.ticket == position_id and position.is_open for position in positions
            )
        return any(
            position.symbol == symbol and position.side is side and position.is_open
            for position in positions
        )

    # -------------------------------------------------------------- orphans

    async def _cancel_orphans(
        self, account_id: int, adapter: ExchangeAdapter, report: AccountReport
    ) -> None:
        """Our orders, resting on the venue, for a trade that is over.

        Recognised by the prefix, matched to a trade by the id inside it, and
        cancelled only when that trade no longer holds a position. An order the
        owner placed by hand has no prefix and is never considered.
        """
        try:
            resting = await adapter.fetch_open_orders()
        except ExchangeError as exc:
            log.warning("reconcile.open_orders_failed", account_id=account_id, error=str(exc))
            return

        ours = [
            snapshot
            for snapshot in resting
            if is_ours(snapshot.client_order_id) and snapshot.client_order_id is not None
        ]
        if not ours:
            return

        async with self._uow.read_only() as uow:
            known = {
                order.client_order_id
                for order in sent(list(await uow.orders.unsettled(exchange_account_id=account_id)))
            }
            active = {
                int(trade.id) for trade in await uow.trades.get_active_for_account(account_id)
            }

        for snapshot in ours:
            client_order_id = snapshot.client_order_id or ""
            if client_order_id in known:
                continue
            owner = trade_id_of(client_order_id)
            if owner is not None and owner in active:
                # The trade is alive and this is one of its orders that we have
                # simply already settled a row for. Leave it: the bracket
                # convergence owns that decision, not this sweep.
                continue
            try:
                await adapter.cancel_order(
                    snapshot.symbol,
                    client_order_id=client_order_id,
                    exchange_order_id=snapshot.exchange_order_id,
                )
            except ExchangeError as exc:  # pragma: no cover - venue-dependent
                log.warning(
                    "reconcile.cancel_failed",
                    account_id=account_id,
                    client_order_id=client_order_id,
                    error=str(exc),
                )
                continue
            report.cancelled_orphans.append(client_order_id)
            log.warning(
                "reconcile.orphan_cancelled",
                account_id=account_id,
                client_order_id=client_order_id,
                symbol=snapshot.symbol,
            )

    # ----------------------------------------------------------- protection

    async def _resync_protection(self, account_id: int, report: AccountReport) -> None:
        """Every position we still hold gets its bracket checked.

        The convergence is idempotent, so on a healthy account this is a read
        and nothing else. On a restart it is what re-places the protection for a
        position that filled while the process was down -- which is exactly the
        case the Binance reference misses: it re-attaches only the entry leg,
        and a position that filled during the outage is never protected again.
        """
        async with self._uow.read_only() as uow:
            trade_ids = [
                int(trade.id)
                for trade in await uow.trades.get_active_for_account(account_id)
                if trade.remaining_qty > ZERO and trade.initial_sl_price is not None
            ]
        for trade_id in trade_ids:
            try:
                found = await self._brackets.sync(trade_id)
            except Exception:
                log.exception(
                    "reconcile.protection_failed", account_id=account_id, trade_id=trade_id
                )
                continue
            if found.changed:
                report.resynced.append(trade_id)


#: How far before the recorded open to look for the venue's executions. The
#: open is stamped when we *learned* of the fill, which can be a moment after it.
VENUE_FILL_SLACK = dt.timedelta(minutes=2)

#: A row stuck in ``submitting`` for longer than a request can take is a crash
#: remnant, and the reconciler may ask the venue about it. Anything younger is
#: still in flight, and settling it races the send.
STALE_SUBMITTING = dt.timedelta(minutes=2)

_EXIT_ORDER_TYPE: dict[OrderPurpose, OrderType] = {
    OrderPurpose.SL: OrderType.STOP_MARKET,
    OrderPurpose.TP: OrderType.TAKE_PROFIT_MARKET,
    OrderPurpose.CLOSE: OrderType.MARKET,
}

_EPOCH = dt.datetime.min.replace(tzinfo=dt.UTC)


def _fill_time(fill: FillSnapshot) -> dt.datetime:
    return fill.timestamp or _EPOCH


def _exit_purpose(trade: Trade, fill: FillSnapshot, average: Decimal) -> OrderPurpose:
    """What a venue-made close was: the stop, a target, or a hand close.

    The venue's order type when it says (BingX: ``STOP``, ``TAKE_PROFIT``,
    ``MARKET``), and otherwise the price: a close on the losing side of the
    entry is taken as the stop, anything else as a close by hand.
    """
    kind = (fill.venue_order_type or "").upper()
    if "TAKE_PROFIT" in kind:
        return OrderPurpose.TP
    if "STOP" in kind or "LIQUID" in kind:
        return OrderPurpose.SL
    if kind in ("MARKET", "LIMIT"):
        return OrderPurpose.CLOSE
    entry = trade.avg_entry_price
    if entry is None:
        return OrderPurpose.CLOSE
    losing = average < entry if trade.side is Side.LONG else average > entry
    return OrderPurpose.SL if losing else OrderPurpose.CLOSE


def _match_tp_leg(legs: Sequence[PositionLeg], price: Decimal) -> PositionLeg | None:
    """The rung a venue-made take-profit belongs to.

    MT5 holds exactly one take-profit on the position -- the last rung of the
    ladder -- so when one rung is still pending it is that one. With several
    pending, the price has to match: linking the wrong rung marks the wrong
    portion of the size as taken out.
    """
    pending = [leg for leg in legs if leg.kind is LegKind.TP and leg.status is not LegStatus.FILLED]
    if len(pending) == 1:
        return pending[0]
    return next(
        (leg for leg in pending if leg.target_price is not None and leg.target_price == price),
        None,
    )


def _append_note(existing: str | None, note: str) -> str:
    return f"{existing}; {note}"[:2000] if existing else note[:2000]


def open_slot_of(trade: Trade) -> tuple[str, Side] | None:
    """The (symbol, side) slot a trade holds, or ``None`` if it holds none."""
    return (trade.symbol, trade.side) if trade.status in ACTIVE_TRADE_STATUSES else None


__all__ = [
    "INTERVAL_SECONDS",
    "AccountReport",
    "ReconcileReport",
    "Reconciler",
    "open_slot_of",
]
