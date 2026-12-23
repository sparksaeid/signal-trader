"""From a parsed signal to a live order, without ever losing track of one.

This is the module the whole project has been building toward, and its shape is
dictated by a single rule:

    **The database learns about an order before the exchange does.**

Everything else follows. The trade row, its legs and its entry orders are all
written -- with the client order ids already minted -- and *committed* before a
packet leaves the process. Then the order is placed inside a shielded critical
section, and a second, short transaction records what the venue said. If that
second commit never happens, the row is still there at ``intent`` with an id the
venue also knows, and the reconciler settles it. There is no sequence of crashes
that produces an order nobody has a record of.

All three reference projects do the opposite -- ``create_order`` first, insert
the row from the response afterwards -- and every one of them can therefore hold
a live position with no database row: unmanaged, unprotected, invisible. In the
XT bot a read timeout after the venue accepted the order is logged as "order
failed", nothing is written, and a real leveraged position is left behind.

Four more things happen here and nowhere else.

**The daily-stat lock.** Every decision is taken while holding
``SELECT ... FOR UPDATE`` on that account's ``daily_stat`` row. That one lock
serialises the whole evaluation: two signals arriving together become a queue
rather than a race, and the second sees the first one's counters. The partial
unique index on ``trade`` is the backstop underneath it, so even a second
*process* cannot open two positions in the same slot.

**Network before lock.** The balance and the mark price are fetched *before* the
transaction opens. A round trip through a proxy inside a database lock is how a
slow venue turns into a database problem, and neither number needs to be
transactionally consistent with the counters -- they are inputs to a size, not
to the decision about whether the size may be taken.

**The stop rides on the entry.** Where the venue supports it the protective stop
is part of the entry request, so the position is protected from the instant it
exists. The Binance reference places the stop *last* -- after a poll notices the
fill, after a database write, after a hard two-second sleep, and after one round
trip per take-profit -- and every one of those is time a real position spends
naked.

**Nothing is retried blindly.** An ambiguous timeout is recorded as ``unknown``
and left for the reconciler, which can ask the venue by our own client order id.
Retrying would be how one signal becomes two positions.

One structural rule holds all of that together: **no ORM row leaves the
transaction that loaded it.** Everything carried between the four transactions
here is a plain value, read out inside the block that owns it. A row read in one
and touched in the next raises ``DetachedInstanceError`` on the attribute access
-- if you are lucky. If the session merely rolled back rather than closing, the
attribute reloads from a *later* state instead, and the decision is taken
against numbers that were not the ones the gates saw.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any

from src.billing.service import entitlements_of
from src.config.logging import get_logger
from src.config.timezones import UnknownTimezoneError
from src.config.timezones import ensure as ensure_timezone
from src.db.base import utcnow
from src.db.models.order import ExchangeOrder
from src.db.models.risk_profile import RiskProfile
from src.db.models.signal import ParsedSignal
from src.db.models.trade import PositionLeg, Trade
from src.db.uow import UnitOfWork, UnitOfWorkFactory
from src.domain.deny import Denial, DenyCode
from src.domain.enums import (
    AuditActor,
    EntryMode,
    EntryOrderType,
    Environment,
    ExchangeCode,
    LegKind,
    LegStatus,
    MarginMode,
    NotificationKind,
    OrderPurpose,
    OrderStatus,
    SignalType,
    TradeMode,
    TradeStatus,
    VenueKind,
)
from src.domain.money import ONE
from src.domain.risk import RiskSettings, with_venue_costs
from src.domain.signal import SignalIntent, split_by_entry
from src.exchanges.errors import (
    AmbiguousResultError,
    ExchangeError,
    NoMarketPriceError,
    SymbolNotSupportedError,
)
from src.exchanges.models import Balance, SymbolSpec
from src.exchanges.port import (
    EntryRequest,
    ExchangeAdapter,
    OrderAck,
    StopSpec,
    make_client_order_id,
)
from src.runtime.adapters import AdapterPool
from src.runtime.lifecycle import Lifecycle
from src.runtime.locks import KeyedLocks, trade_key
from src.trading.amend import SignalAmender
from src.trading.context import (
    SignalNotActionableError,
    build_gate_context,
    gate_settings_from,
    local_date,
    risk_settings_from,
    signal_intent_from,
)
from src.trading.entries import EntryShape, opening_order_side, shape_entry
from src.trading.fills import refresh
from src.trading.gates import GateSettings
from src.trading.orders import verify_ack
from src.trading.planner import TradePlan, plan_trade
from src.trading.routing import DENIAL_LABELS, ResolvedRoute, RouteDenial

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    """What happened to one signal on one account.

    There is one of these per (signal, account) pair, including for the boring
    cases. "Nothing happened" is an answer an operator needs as much as any
    other, and returning ``None`` for it is how a fan-out silently loses a leg.
    """

    account_id: int
    status: TradeStatus
    trade_id: int | None = None
    denial: Denial | None = None
    detail: str = ""
    warnings: tuple[str, ...] = ()

    @property
    def opened(self) -> bool:
        return self.status in (TradeStatus.PENDING, TradeStatus.OPENING, TradeStatus.OPEN)


@dataclass(frozen=True, slots=True)
class _Account:
    """The account, as plain values read inside the transaction that loaded it."""

    id: int
    label: str
    environment: Environment


@dataclass(frozen=True, slots=True)
class _Profile:
    """The resolved risk profile, likewise.

    Only the fields something after the read actually uses. Keeping the ORM row
    would be shorter and would be a row outliving its session -- and the failure
    mode is not a clean error but a decision taken against a reloaded value.
    """

    id: int
    name: str
    margin_mode: MarginMode
    entry_order_type: EntryOrderType
    timezone: str
    expiration_minutes: int
    leverage: int
    #: The profile half of ``trade.risk_profile_snapshot``, frozen at read time.
    snapshot: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _Inputs:
    """Everything read before the lock, none of it written yet, none of it a row."""

    intent: SignalIntent
    risk: RiskSettings
    gates: GateSettings
    profile: _Profile
    account: _Account
    spec: SymbolSpec
    mark_price: Decimal
    balance: Balance
    #: Which rung of a split signal this is, 1-based. A two-entry signal
    #: becomes two trades (the client's reading of a tiered signal), and the
    #: trade row, the idempotency check and the notifications all carry the
    #: number so "پله ۱ از ۲" is a fact in the database, not a guess.
    entry_seq: int = 1
    entry_total: int = 1


@dataclass(slots=True)
class _Placement:
    """What the decision transaction produced, and the orders it authorised."""

    trade_id: int
    plan: TradePlan
    correlation_id: str | None
    notes: list[str] = field(default_factory=list)


class Executor:
    """Turns parsed signals into positions. The only thing that places an entry.

    Constructed once, in the composition root, and shared by the execution
    worker, the API and the bot. Sharing it is what keeps "there is exactly one
    sizing path and one order path" true: the Mini App's manual-open button
    calls this, so a hand-placed trade passes the same thirteen gates as one
    that arrived from a channel.
    """

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        adapters: AdapterPool,
        *,
        lifecycle: Lifecycle | None = None,
        locks: KeyedLocks | None = None,
        amender: SignalAmender | None = None,
    ) -> None:
        self._uow = uow_factory
        self._adapters = adapters
        #: Consulted before a signal is planned: an edited revision of a
        #: message that already produced a trade changes that trade instead.
        self._amender = amender
        self._lifecycle = lifecycle or Lifecycle()
        # `is not None`, not `or`: KeyedLocks defines __len__, so an empty one is
        # falsy and `locks or KeyedLocks()` silently discarded the shared table
        # every caller passes -- see the note in runtime/locks.py.
        self._locks = locks if locks is not None else KeyedLocks()

    # ------------------------------------------------------------------ api

    async def execute_signal(self, parsed_signal_id: int) -> list[ExecutionOutcome]:
        """Act on one parsed signal, on every account its channel routes to.

        **Only a signal that opens a position.** A channel message that manages
        an existing one -- "move to risk-free", "close half", "stop to entry" --
        is read, recorded, and deliberately not acted on. That is the client's
        instruction of 2026-08-24 and it holds until they say otherwise: the
        criterion is signals, and risk management belongs to the owner and to
        this bot rather than to the channel. Refused here, before any row
        exists, rather than by a gate: a denial row per management message would
        turn the most common kind of traffic in these channels into a backlog of
        refusals nobody wants to read.

        Routing failures are returned rather than raised. A channel pointed at
        an account that no longer exists is a settings problem the owner has to
        see, not an exception that kills the worker mid-queue.
        """
        async with self._uow.read_only() as uow:
            signal = await uow.signals.get(parsed_signal_id)
            if signal is None:
                log.warning("execute.signal_missing", parsed_signal_id=parsed_signal_id)
                return []
            if signal.signal_type is not SignalType.OPEN:
                log.info(
                    "execute.management_ignored",
                    parsed_signal_id=parsed_signal_id,
                    signal_type=signal.signal_type.value,
                    detail="channel-side management is not acted on (client, 2026-08-24)",
                )
                return []
            # Billing gates new entries only. The bracket manager, watchdog,
            # reconciler and closer never read this, so an expired subscription
            # can never remove protection from a live position.
            entitlements = await entitlements_of(uow)
            routes: list[ResolvedRoute]
            denial: RouteDenial | None
            if not entitlements.can_trade:
                routes, denial = (
                    [],
                    RouteDenial(
                        "subscription_inactive",
                        "the subscription is not active, so no new position is opened",
                    ),
                )
            else:
                routes, denial = await self._routes_for(uow, signal)
            recorded = signal.route_denial_code

        if self._amender is not None:
            amendment = await self._amender.consider(parsed_signal_id)
            if amendment.handled:
                return []

        # Outside the read-only block, because that one "always rolls back".
        #
        # This is where the reason used to be lost. `_routes_for` set
        # `signal.route_denial_code` on a row loaded in a transaction whose
        # whole contract is that it never commits, so the field the signals
        # screen reads was written and thrown away on every single refusal --
        # and the card fell back to "not acted on yet", which is the one
        # sentence that is never useful.
        wanted = denial.code if denial is not None else None
        if wanted != recorded:
            await self._record_why_nothing_happened(parsed_signal_id, denial)
        if denial is not None:
            return []

        outcomes = [
            outcome
            for route in routes
            for outcome in await self.open_trade(parsed_signal_id, route)
        ]

        # **An outcome that no trade row backs is invisible, so write it down.**
        #
        # The signals card draws its per-account rows off trades. Seven
        # `_skipped` paths and `SignalNotActionableError` return an
        # `ExecutionOutcome` with no `trade_id` -- the account was gone, no
        # profile resolved, the adapter never started, the venue would not
        # answer -- and the card had nothing to draw, so it fell back to "not
        # acted on yet". Forever, on a signal the system had already given up on.
        if outcomes and not any(outcome.trade_id is not None for outcome in outcomes):
            failed = next(
                (o for o in outcomes if o.status in (TradeStatus.ERROR, TradeStatus.DENIED)),
                None,
            )
            if failed is not None:
                await self._record_why_nothing_happened(
                    parsed_signal_id,
                    RouteDenial(_why(failed), failed.detail or "the trade was never started"),
                )
        return outcomes

    async def _record_why_nothing_happened(
        self, parsed_signal_id: int, denial: RouteDenial | None
    ) -> None:
        """Persist -- or clear -- the reason a signal produced no trade at all.

        Its own short write transaction, and only when the value actually
        changes: the common case is a signal that routes fine and has nothing
        recorded, and paying a write for every one of those to store ``None``
        over ``None`` would be a transaction per signal for no reason.

        **And say it out loud.** A routing refusal used to exist only on the
        signal row -- the Mini App could show it, the owner's phone could not.
        The client tests by posting into a channel and watching the chat, so a
        silent refusal is reported as a broken channel. Edits are excluded:
        the amender announces those itself.
        """
        async with self._uow() as uow:
            signal = await uow.signals.get(parsed_signal_id)
            if signal is None:  # pragma: no cover - it was there a moment ago
                return
            code = denial.code if denial is not None else None
            if signal.route_denial_code == code:
                # Unchanged. `ExecutionWorker._unacted` hands a signal that
                # produced no trade back every two seconds for fifteen minutes,
                # so writing the same sentence each time would be four hundred
                # transactions per failing signal -- on a box with one core.
                return
            signal.route_denial_code = code
            signal.route_denial_detail = denial.detail if denial is not None else None
            if code is not None and code not in ("edit_applied", "edit_ignored"):
                words = DENIAL_LABELS.get(
                    code, ("این سیگنال معامله نشد.", "This signal was not traded.")
                )
                await uow.outbox.enqueue(
                    kind=NotificationKind.SIGNAL_REJECTED,
                    payload={
                        "parsed_signal_id": parsed_signal_id,
                        "symbol": signal.symbol_canonical or "",
                        "side": signal.side.value if signal.side else "",
                        "code": code,
                        "message_fa": words[0],
                        "message_en": words[1],
                        "detail": denial.detail if denial is not None else None,
                    },
                    dedupe_key=f"route_denied:{parsed_signal_id}",
                )

    async def open_trade(
        self, parsed_signal_id: int, route: ResolvedRoute
    ) -> list[ExecutionOutcome]:
        """One signal, one account, start to finish -- per entry rung.

        A tiered signal under the ``LADDER`` entry mode becomes one trade per
        entry rung (the client's reading, fixed 2026-09-29): two entry points
        are two trades, each with the signal's own stop and targets and its
        allocation share of the risk budget. Every rung walks the full
        decide-then-place path on its own, so one rung filling says nothing
        about another. ``FIRST_ONLY`` and ``AVERAGE`` keep their meanings -- one
        trade, at the first rung or at the average -- and every market-entry
        signal is one trade wherever the market is now.

        The loop stops at the first denial. A rung-level refusal (below the
        venue minimum) could in principle pass on a smaller later rung, but
        opening only the tail of a signal whose head was refused is not the
        trade the channel described; the denial is written down and the loop
        ends.

        Serialised per (account, symbol) so two signals for the same market
        cannot interleave their bracket conversations. The database constraints
        are the real guarantee; this lock keeps the common case from having to
        rely on them.
        """
        try:
            prepared = await self._prepare(parsed_signal_id, route)
        except SignalNotActionableError as exc:
            log.info("execute.not_actionable", parsed_signal_id=parsed_signal_id, reason=str(exc))
            return [
                ExecutionOutcome(
                    account_id=route.exchange_account_id,
                    status=TradeStatus.DENIED,
                    denial=Denial(DenyCode.NOT_ACTIONABLE, {"detail": str(exc)}),
                    detail=str(exc),
                )
            ]

        if isinstance(prepared, ExecutionOutcome):
            return [prepared]

        # Only the LADDER mode reads the tiered signal as several trades. The
        # other modes say, in their own names, "one trade from this ladder" --
        # FIRST_ONLY takes the best rung, AVERAGE blends them -- and the
        # planner below applies them to the one intent it is given.
        tiered = (
            prepared.risk.entry_mode is EntryMode.LADDER
            and len(prepared.intent.entries) > 1
            and not prepared.intent.market_entry
        )
        rungs = (
            split_by_entry(
                prepared.intent,
                max_entries=prepared.risk.max_entries,
                allocation=prepared.risk.entry_allocation,
            )
            if tiered
            else ((prepared.intent, ONE),)
        )
        outcomes: list[ExecutionOutcome] = []
        for entry_seq, (intent, share) in enumerate(rungs, start=1):
            inputs = replace(
                prepared,
                intent=intent,
                risk=replace(prepared.risk, risk_value=prepared.risk.risk_value * share),
                entry_seq=entry_seq,
                entry_total=len(rungs),
            )
            async with self._locks.hold(trade_key(route.exchange_account_id, intent.symbol)):
                decided = await self._decide(parsed_signal_id, route, inputs)
                if isinstance(decided, ExecutionOutcome):
                    outcomes.append(decided)
                    if decided.status is TradeStatus.DENIED:
                        break
                    continue
                outcomes.append(await self._place_entries(route, inputs, decided))
        return outcomes

    # ------------------------------------------------------------- prologue

    async def _prepare(
        self, parsed_signal_id: int, route: ResolvedRoute
    ) -> _Inputs | ExecutionOutcome:
        """Everything that can be worked out without writing anything.

        Includes the two network reads -- balance and mark price -- on purpose:
        they belong here, outside the lock, where being slow costs only this
        signal's latency rather than every other account's.
        """
        async with self._uow.read_only() as uow:
            signal = await uow.signals.get(parsed_signal_id)
            if signal is None:
                return self._skipped(route, "the parsed signal is gone")

            row = await uow.accounts.get(route.exchange_account_id)
            if row is None:
                return self._skipped(route, f"account {route.exchange_account_id} does not exist")

            profile_row = await uow.risk_profiles.resolve(
                channel_id=route.channel_id,
                exchange_account_id=row.id,
                preferred_id=route.risk_profile_id,
            )
            if profile_row is None:
                return self._skipped(route, "no risk profile resolves for this channel and account")

            # Read out here, inside the transaction that owns these rows.
            targets = await uow.signals.targets(parsed_signal_id)
            intent = signal_intent_from(signal, targets, invert=route.invert_side)
            risk = risk_settings_from(profile_row, size_multiplier=route.size_multiplier)
            risk = with_venue_costs(risk, row.venue_kind)
            if row.venue_kind is VenueKind.MT5:
                # MT5 holds one take-profit on the position. The profile's
                # ladder is still read: the last target rides on the entry and
                # the earlier rungs are closed by the target manager at market.
                # Forcing tp_count=1 here silently discarded TP2/TP3, which is
                # the bug this branch used to cause.
                #
                # Leverage at a broker is an account setting, not a per-trade
                # choice: `order_send` has no leverage field. Sizing against the
                # profile's 10x when the account is 1:300 overstates margin
                # thirtyfold and can shrink or refuse a trade the broker would
                # accept. Use the terminal's number, which the heartbeat stores.
                link = await uow.mt5_links.for_account(int(row.id))
                snapshot = link.account_snapshot if link is not None else None
                # The heartbeat stores the account fields at the top level; an
                # older shape nested them under "account". Accept both.
                account_info = snapshot.get("account") if isinstance(snapshot, dict) else None
                broker_leverage = int((account_info or snapshot or {}).get("leverage") or 0)
                if broker_leverage > 0:
                    risk = replace(risk, leverage=broker_leverage, max_leverage=broker_leverage)
            gates = gate_settings_from(
                profile_row, allow_parallel_same_symbol=route.allow_parallel_same_symbol
            )
            account = _Account(id=int(row.id), label=row.label, environment=row.environment)
            profile = _profile_facts(profile_row, risk, route)

        try:
            # Off the loop, and before the lock. Resolving a zone is a file read
            # the first time it is mentioned, and the first mention used to be
            # inside the decision transaction -- blocking the event loop while
            # holding the daily-stat lock.
            await ensure_timezone(profile.timezone)
        except UnknownTimezoneError as exc:
            return self._skipped(route, str(exc))

        adapter = self._adapters.find(account.id)
        if adapter is None:
            return self._skipped(route, f"account {account.label} has no started adapter")

        try:
            spec = adapter.spec(intent.symbol)
        except SymbolNotSupportedError:
            # Not an error path. An unlisted symbol is a decision, with a deny
            # code the owner can read, rather than an exception -- and it is
            # taken here because the gate that would take it needs a market.
            #
            # A newly connected MT5 link is the one exception: the terminal can
            # answer `sync_symbols` before it has published its instrument list,
            # and the old adapter persisted that empty answer. Ask once more
            # before denying; the worker is up by the time a signal arrives.
            if adapter.code == ExchangeCode.MT5.value:
                try:
                    await adapter.load_markets(reload=True)
                    spec = adapter.spec(intent.symbol)
                except ExchangeError:
                    return await self._deny_early(
                        parsed_signal_id,
                        route,
                        account,
                        profile,
                        intent,
                        Denial(DenyCode.UNKNOWN_SYMBOL, {"symbol": intent.symbol}),
                    )
            else:
                return await self._deny_early(
                    parsed_signal_id,
                    route,
                    account,
                    profile,
                    intent,
                    Denial(DenyCode.UNKNOWN_SYMBOL, {"symbol": intent.symbol}),
                )
        # Carry the venue's own symbol from here on. MT5 reports `EURUSD` while
        # the parser canonicalises `EUR/USD:USDT`; trade rows, positions and
        # bracket lookups all have to speak one name or the reconciler sees a
        # position it cannot match. For BingX the two are already identical.
        intent = replace(intent, symbol=spec.symbol)

        try:
            mark_price = await adapter.mark_price(intent.symbol)
            # The ping that fetched the price can also have populated a zero
            # tick_value on the live symbol spec (GBPNZD/NZD quote). Re-read the
            # spec so sizing uses the real value.
            spec = adapter.spec(intent.symbol)
            balance = await adapter.fetch_balance()
        except NoMarketPriceError:
            # The bridge and terminal answered, but this account has no live
            # quote for the symbol (the live Aron account streams XAUUSD while
            # USDCAD/GBPNZD stay silent). That is one clear denial, not
            # "the exchange did not respond" retried every few seconds.
            return await self._deny_early(
                parsed_signal_id,
                route,
                account,
                profile,
                intent,
                Denial(DenyCode.NO_MARKET_PRICE, {"symbol": intent.symbol}),
            )
        except ExchangeError as exc:
            return self._skipped(route, f"could not read the venue: {exc}")

        return _Inputs(
            intent=intent,
            risk=risk,
            gates=gates,
            profile=profile,
            account=account,
            spec=spec,
            mark_price=mark_price,
            balance=balance,
        )

    # ------------------------------------------------------------- decision

    async def _decide(
        self, parsed_signal_id: int, route: ResolvedRoute, inputs: _Inputs
    ) -> _Placement | ExecutionOutcome:
        """Gate, size, and commit the intent. One transaction, one lock."""
        now = utcnow()
        async with self._uow() as uow:
            account = inputs.account
            profile = inputs.profile
            stat = await uow.daily_stats.get_for_update(
                exchange_account_id=account.id,
                stat_date=local_date(now, profile.timezone),
                timezone=profile.timezone,
            )
            # Re-read inside the lock. The health and breaker state the gates
            # look at are exactly the fields another task changes while a
            # signal is being prepared, so the values from the prologue would
            # be a snapshot rather than a fact.
            account_row = await uow.accounts.get(account.id)
            if account_row is None:  # pragma: no cover - deleted mid-decision
                return self._skipped(route, "the account was removed while deciding")

            existing = await uow.trades.for_signal(
                parsed_signal_id=parsed_signal_id,
                exchange_account_id=account.id,
                entry_seq=inputs.entry_seq,
            )
            if existing is not None:
                return ExecutionOutcome(
                    account_id=account.id,
                    status=existing.status,
                    trade_id=existing.id,
                    detail="this signal has already been acted on for this account",
                )

            signal = await uow.signals.get(parsed_signal_id)
            raw = await uow.messages.get(signal.raw_message_id) if signal is not None else None
            context = await build_gate_context(
                uow,
                now=now,
                intent=inputs.intent,
                settings=inputs.gates,
                account=account_row,
                stat=stat,
                market=inputs.spec,
                received_at=raw.received_at if raw is not None else None,
                expires_at=signal.expires_at if signal is not None else None,
            )

            result = plan_trade(
                signal=inputs.intent,
                risk=inputs.risk,
                context=context,
                market=inputs.spec,
                equity=inputs.balance.sizing_base,
                free_margin=inputs.balance.free,
                reference_price=inputs.mark_price,
                market_max_leverage=inputs.spec.max_leverage,
            )
            if result.plan is None:
                denial = result.denial or Denial(
                    DenyCode.GATE_ERROR, {"detail": "no plan and no denial"}
                )
                return await self._deny_inside_lock(
                    uow, parsed_signal_id, route, inputs, denial, now
                )

            plan = result.plan
            trade = self._trade_row(uow, parsed_signal_id, route, inputs, plan, now)
            await uow.flush()  # the id every client order id is built from

            self._leg_rows(uow, trade, plan)
            shapes = self._shape_entries(inputs, plan)
            self._entry_order_rows(uow, trade, plan, shapes)

            stat.trades_opened += 1
            await uow.audit.record(
                actor=AuditActor.SYSTEM,
                action="trade.intent",
                entity_type="trade",
                entity_id=trade.id,
                after=trade.risk_profile_snapshot,
                correlation_id=trade.correlation_id,
            )
            await uow.outbox.enqueue(
                kind=NotificationKind.ORDERS_REGISTERED,
                payload={
                    "trade_id": trade.id,
                    "account": account.label,
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "qty": str(trade.planned_qty),
                    "entries": len(plan.sizing.legs),
                    "targets": len(plan.targets),
                    "stop": str(trade.sl_price),
                    "risk_usd": str(trade.planned_risk_usd),
                    "entry_seq": inputs.entry_seq,
                    "entry_total": inputs.entry_total,
                    "warnings": list(plan.warnings),
                },
                dedupe_key=f"orders_registered:{trade.id}",
                correlation_id=trade.correlation_id,
            )
            return _Placement(
                trade_id=int(trade.id),
                plan=plan,
                correlation_id=trade.correlation_id,
                notes=list(plan.warnings),
            )

    async def _deny_inside_lock(
        self,
        uow: UnitOfWork,
        parsed_signal_id: int,
        route: ResolvedRoute,
        inputs: _Inputs,
        denial: Denial,
        now: dt.datetime,
    ) -> ExecutionOutcome:
        """A refusal is a row, not a log line.

        Every denial is stored with its code and its details, because "why did
        it not trade that one" is the question the owner asks most often and the
        reference projects could only answer it by reading stdout.
        """
        trade = uow.trades.add(
            Trade(
                parsed_signal_id=parsed_signal_id,
                channel_id=route.channel_id,
                exchange_account_id=inputs.account.id,
                symbol=inputs.intent.symbol,
                exchange_symbol=inputs.spec.exchange_symbol,
                side=inputs.intent.side,
                mode=_mode_for(inputs.account.environment),
                status=TradeStatus.DENIED,
                deny_reason=denial.code.value,
                deny_details=_stringify(denial.detail),
                leverage=max(1, inputs.profile.leverage),
                margin_mode=inputs.profile.margin_mode,
                entry_seq=inputs.entry_seq,
                risk_profile_snapshot=_snapshot(inputs, plan=None),
                correlation_id=str(uuid.uuid4()),
                created_at=now,
            )
        )
        await uow.flush()
        await self._announce_denial(uow, trade, denial, inputs.account.label)
        log.info(
            "execute.denied",
            trade_id=trade.id,
            symbol=trade.symbol,
            side=trade.side.value,
            reason=denial.code.value,
            account=inputs.account.label,
        )
        return ExecutionOutcome(
            account_id=inputs.account.id,
            status=TradeStatus.DENIED,
            trade_id=trade.id,
            denial=denial,
            detail=denial.message(),
        )

    async def _deny_early(
        self,
        parsed_signal_id: int,
        route: ResolvedRoute,
        account: _Account,
        profile: _Profile,
        intent: SignalIntent,
        denial: Denial,
    ) -> ExecutionOutcome:
        """The one refusal taken before the lock: the venue does not list this market.

        It cannot wait for the gates, because every gate after ``symbol_known``
        needs a :class:`SymbolSpec` that does not exist. Recorded the same way a
        gated denial is, so the owner sees one kind of row rather than two.
        """
        async with self._uow() as uow:
            # Rung 1 stands for the whole signal here: the early refusals
            # (unknown symbol) are about the market, not about one rung, and
            # they run before the split exists.
            existing = await uow.trades.for_signal(
                parsed_signal_id=parsed_signal_id,
                exchange_account_id=account.id,
                entry_seq=1,
            )
            if existing is not None:
                return ExecutionOutcome(
                    account_id=account.id, status=existing.status, trade_id=existing.id
                )
            trade = uow.trades.add(
                Trade(
                    parsed_signal_id=parsed_signal_id,
                    channel_id=route.channel_id,
                    exchange_account_id=account.id,
                    symbol=intent.symbol,
                    side=intent.side,
                    mode=_mode_for(account.environment),
                    status=TradeStatus.DENIED,
                    deny_reason=denial.code.value,
                    deny_details=_stringify(denial.detail),
                    leverage=max(1, profile.leverage),
                    margin_mode=profile.margin_mode,
                    entry_seq=1,
                    correlation_id=str(uuid.uuid4()),
                )
            )
            await uow.flush()
            await self._announce_denial(uow, trade, denial, account.label)
            return ExecutionOutcome(
                account_id=account.id,
                status=TradeStatus.DENIED,
                trade_id=trade.id,
                denial=denial,
                detail=denial.message(),
            )

    # --------------------------------------------------------------- rows

    def _trade_row(
        self,
        uow: UnitOfWork,
        parsed_signal_id: int,
        route: ResolvedRoute,
        inputs: _Inputs,
        plan: TradePlan,
        now: dt.datetime,
    ) -> Trade:
        return uow.trades.add(
            Trade(
                parsed_signal_id=parsed_signal_id,
                channel_id=route.channel_id,
                exchange_account_id=inputs.account.id,
                symbol=plan.symbol,
                exchange_symbol=inputs.spec.exchange_symbol,
                side=plan.side,
                mode=_mode_for(inputs.account.environment),
                status=TradeStatus.PENDING,
                entry_seq=inputs.entry_seq,
                leverage=plan.sizing.leverage,
                margin_mode=inputs.profile.margin_mode,
                planned_qty=plan.sizing.qty_total,
                planned_notional_usd=plan.sizing.notional_usd,
                planned_risk_usd=plan.sizing.projected_loss_usd,
                sl_price=plan.stop_price,
                initial_sl_price=plan.stop_price,
                risk_profile_snapshot=_snapshot(inputs, plan=plan),
                expires_at=now + dt.timedelta(minutes=inputs.profile.expiration_minutes),
                correlation_id=str(uuid.uuid4()),
                created_at=now,
            )
        )

    def _leg_rows(self, uow: UnitOfWork, trade: Trade, plan: TradePlan) -> None:
        """The stop and the ladder, as rows, before either is placed.

        The stop is one *logical* leg however many physical orders end up
        holding it -- on a laddered entry each entry order carries its own
        attached stop -- so consolidating them later cannot look like the
        position acquiring a second stop.

        The take-profit legs are written at their planned quantities and
        re-derived from what actually fills. The Binance reference sizes its
        take-profits from the planned amount and never revisits them, so a
        partially filled entry leaves reduce-only orders for a position that
        does not exist.
        """
        uow.session.add(
            PositionLeg(
                trade_id=trade.id,
                kind=LegKind.SL,
                leg_index=1,
                target_price=plan.stop_price,
                planned_qty=plan.sizing.qty_total,
                status=LegStatus.PENDING,
            )
        )
        for target in plan.targets:
            uow.session.add(
                PositionLeg(
                    trade_id=trade.id,
                    kind=LegKind.TP,
                    leg_index=target.index,
                    target_price=target.price,
                    share_pct=target.share_pct,
                    planned_qty=target.qty,
                    status=LegStatus.PENDING,
                )
            )

    def _shape_entries(self, inputs: _Inputs, plan: TradePlan) -> tuple[EntryShape, ...]:
        # A signal that says "market" is filled now, whatever the profile's
        # preference for signals that name a price.
        preference = (
            EntryOrderType.MARKET if inputs.intent.market_entry else inputs.profile.entry_order_type
        )
        return tuple(
            shape_entry(
                side=plan.side,
                entry_price=leg.price,
                mark_price=inputs.mark_price,
                preference=preference,
                min_stop_distance=inputs.spec.min_stop_distance,
            )
            for leg in plan.sizing.legs
        )

    def _entry_order_rows(
        self, uow: UnitOfWork, trade: Trade, plan: TradePlan, shapes: Sequence[EntryShape]
    ) -> None:
        """One ``intent`` row per entry leg, with its client order id already set."""
        for index, (leg, shape) in enumerate(zip(plan.sizing.legs, shapes, strict=True), start=1):
            uow.orders.add(
                ExchangeOrder(
                    trade_id=trade.id,
                    exchange_account_id=trade.exchange_account_id,
                    client_order_id=make_client_order_id(
                        trade_id=trade.id,
                        purpose=OrderPurpose.ENTRY,
                        leg=index,
                        nonce=uuid.uuid4().hex[:8],
                    ),
                    symbol=trade.symbol,
                    purpose=OrderPurpose.ENTRY,
                    order_type=shape.order_type,
                    side=opening_order_side(trade.side),
                    reduce_only=False,
                    price=shape.price,
                    trigger_price=shape.trigger_price,
                    amount=leg.qty,
                    status=OrderStatus.INTENT,
                    request_payload={
                        "reason": shape.reason,
                        "stop_loss": str(plan.stop_price),
                        "market_on_expiry": shape.market_on_expiry,
                        "share_pct": str(leg.share_pct),
                    },
                )
            )

    # -------------------------------------------------------------- placing

    async def _place_entries(
        self, route: ResolvedRoute, inputs: _Inputs, placement: _Placement
    ) -> ExecutionOutcome:
        """Send every entry order, recording each answer as it arrives.

        Each leg is placed and recorded on its own. One leg failing leaves a
        smaller position than planned, which is a warning; it does not unwind
        the legs that succeeded, because unwinding means market-closing a
        position that is already protected. The MT reference does roll the whole
        ladder back on a partial failure, and it is right to: over there nothing
        has filled yet, so a rollback costs nothing. Here it would cost a
        round trip, a fee, and the trade.
        """
        adapter = self._adapters.get(inputs.account.id)
        await self._configure_venue(adapter, inputs, placement)

        requests = await self._entry_requests(adapter, placement)
        placed = 0
        warnings: list[str] = []
        for client_order_id, request in requests:
            ok, warning = await self._place_one_entry(
                placement.trade_id, inputs.account.id, adapter, client_order_id, request
            )
            placed += int(ok)
            if warning:
                warnings.append(warning)

        return await self._settle_after_entries(
            route, placement, placed=placed, total=len(requests), warnings=warnings
        )

    async def _entry_requests(
        self, adapter: ExchangeAdapter, placement: _Placement
    ) -> list[tuple[str, EntryRequest]]:
        """Build the requests from the committed rows, not from the plan.

        Deliberately re-read: the rows are what the reconciler will settle
        against, so the order that is sent has to be the order that was
        recorded. Building the request from an in-memory plan would allow the
        two to differ by a rounding, and the difference would only ever be
        discovered by a mismatch nobody could explain.
        """
        stop = StopSpec(trigger_price=placement.plan.stop_price)
        attach = adapter.capabilities.stop_on_entry
        # A venue with one TP per position (MT5) gets the **last** target
        # attached to the entry. The earlier rungs are taken at market by the
        # target manager as the price reaches them, so the whole ladder is read
        # instead of silently discarding TP2/TP3.
        take_profit = None
        if not adapter.capabilities.multi_target_positions and placement.plan.targets:
            take_profit = StopSpec(trigger_price=placement.plan.targets[-1].price)

        async with self._uow.read_only() as uow:
            rows = [
                order
                for order in await uow.orders.for_trade(placement.trade_id)
                if order.purpose is OrderPurpose.ENTRY and order.status is OrderStatus.INTENT
            ]
            rows.sort(key=lambda row: row.client_order_id)
            return [
                (
                    row.client_order_id,
                    EntryRequest(
                        symbol=row.symbol,
                        side=row.side,
                        amount=row.amount,
                        client_order_id=row.client_order_id,
                        order_type=row.order_type,
                        price=row.price,
                        trigger_price=row.trigger_price,
                        stop_loss=stop if attach else None,
                        take_profit=take_profit,
                        leverage=placement.plan.sizing.leverage,
                    ),
                )
                for row in rows
            ]

    async def _place_one_entry(
        self,
        trade_id: int,
        account_id: int,
        adapter: ExchangeAdapter,
        client_order_id: str,
        request: EntryRequest,
    ) -> tuple[bool, str]:
        """Place one entry, and record the outcome whatever it is.

        The ``unknown`` branch is the important one. A timeout after transmit is
        not a failure -- the order may well be live -- so it is recorded as a
        question rather than an answer, and only the reconciler, holding our own
        client order id, is allowed to settle it.
        """
        await self._mark(account_id, client_order_id, OrderStatus.SUBMITTING)
        try:
            ack = await self._lifecycle.shield(
                adapter.place_entry(request),
                name="place_entry",
                trade_id=trade_id,
                client_order_id=client_order_id,
            )
        except AmbiguousResultError as exc:
            await self._mark(account_id, client_order_id, OrderStatus.UNKNOWN, error=str(exc))
            log.error(
                "execute.entry_ambiguous",
                trade_id=trade_id,
                client_order_id=client_order_id,
                error=str(exc),
            )
            return False, f"{client_order_id}: outcome unknown, left for the reconciler"
        except ExchangeError as exc:
            await self._mark(account_id, client_order_id, OrderStatus.REJECTED, error=str(exc))
            log.warning(
                "execute.entry_rejected",
                trade_id=trade_id,
                client_order_id=client_order_id,
                error=str(exc),
            )
            return False, f"{client_order_id}: {exc}"

        await self._record_ack(trade_id, ack)
        await verify_ack(
            self._uow,
            adapter=adapter,
            account_id=account_id,
            trade_id=trade_id,
            ack=ack,
            symbol=request.symbol,
        )
        return True, ""

    async def _configure_venue(
        self, adapter: ExchangeAdapter, inputs: _Inputs, placement: _Placement
    ) -> None:
        """Leverage and margin mode: best effort, and loudly when it fails.

        Not fatal, and that is a judgement rather than an oversight. This
        position was sized from the distance to its stop, so the loss it can
        produce does not depend on the leverage; what leverage changes is how
        much margin it consumes and how close the liquidation price sits. A
        venue that refuses the call almost always refuses because the value is
        already what we asked for, and treating that as a reason not to trade
        would stop the account on a no-op. It is recorded on the trade, and the
        entry that follows either fits the margin or is rejected cleanly.
        """
        symbol = placement.plan.symbol
        settings: list[tuple[str, str, Any]] = []
        if adapter.capabilities.set_margin_mode:
            settings.append(
                (
                    "margin_mode",
                    inputs.profile.margin_mode.value,
                    adapter.set_margin_mode(symbol, inputs.profile.margin_mode),
                )
            )
        if adapter.capabilities.set_leverage:
            settings.append(
                (
                    "leverage",
                    str(placement.plan.sizing.leverage),
                    adapter.set_leverage(symbol, placement.plan.sizing.leverage),
                )
            )

        for what, value, call in settings:
            try:
                await call
            except ExchangeError as exc:
                placement.notes.append(f"{what} could not be set to {value}: {exc}")
                log.warning(
                    "execute.venue_setting_failed",
                    setting=what,
                    symbol=symbol,
                    value=value,
                    account_id=inputs.account.id,
                    error=str(exc),
                )

    # ------------------------------------------------------------ recording

    async def _mark(
        self, account_id: int, client_order_id: str, status: OrderStatus, *, error: str = ""
    ) -> None:
        """Move one order row to a new status, in its own short transaction."""
        async with self._uow() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=account_id, client_order_id=client_order_id
            )
            if order is None:  # pragma: no cover - the row was committed above
                log.error("execute.order_row_missing", client_order_id=client_order_id)
                return
            order.status = status
            if status is OrderStatus.SUBMITTING:
                order.submit_attempts += 1
            if error:
                order.error_message = error[:2000]
                order.closed_at = utcnow()

    async def _record_ack(self, trade_id: int, ack: OrderAck) -> None:
        """Write what the venue said about one entry order."""
        async with self._uow() as uow:
            trade = await uow.trades.get(trade_id)
            if trade is None:  # pragma: no cover
                return
            order = await uow.orders.get_by_client_id(
                exchange_account_id=trade.exchange_account_id,
                client_order_id=ack.client_order_id,
            )
            if order is None:  # pragma: no cover
                return

            order.exchange_order_id = ack.exchange_order_id
            order.status = OrderStatus.SUBMITTED if ack.status is OrderStatus.INTENT else ack.status
            order.filled = ack.filled
            order.avg_fill_price = ack.average
            order.placed_at = ack.submitted_at or utcnow()
            order.response_payload = _jsonable(ack.raw)

            if trade.exchange_position_id is None and ack.exchange_order_id:
                # MT5's position ticket is the opening order ticket; keeping it
                # lets the reconciler match the position by identity, not by
                # `(symbol, side)`.
                trade.exchange_position_id = ack.exchange_order_id

            if ack.stop_attached:
                # The venue holds the stop from the moment this order fills,
                # which is the zero-naked-window guarantee. Confirmed here
                # rather than after a fill is observed, because "after" is
                # exactly the window the reference projects leave open.
                trade.sl_confirmed = True
            if trade.status is TradeStatus.PENDING:
                # Only ever forward. A stream event may already have promoted
                # this trade to OPEN while the ack was in flight, and the
                # Binance reference has precisely that race: its own write lands
                # after the monitor's and reverts a filled order to 'pending'.
                trade.status = TradeStatus.OPENING

            # A market entry is already filled by the time the acknowledgement
            # comes back. Recomputing here rather than waiting for a stream
            # event means the position is OPEN -- and therefore visible to the
            # protection watchdog -- from the moment we know it exists.
            await refresh(uow, trade_id)

    async def _settle_after_entries(
        self,
        route: ResolvedRoute,
        placement: _Placement,
        *,
        placed: int,
        total: int,
        warnings: list[str],
    ) -> ExecutionOutcome:
        """Decide what the trade's state is now that every leg has an answer."""
        notes = [*placement.notes, *warnings]
        async with self._uow() as uow:
            trade = await uow.trades.get(placement.trade_id)
            if trade is None:  # pragma: no cover
                return self._skipped(route, "the trade row vanished")

            orders = await uow.orders.for_trade(trade.id)
            unknown = any(order.status is OrderStatus.UNKNOWN for order in orders)

            if placed == 0 and not unknown:
                # Nothing reached the venue and nothing is in doubt: this trade
                # never happened, and saying so is better than leaving a row
                # that looks like a position waiting to open.
                trade.status = TradeStatus.FAILED
                await uow.outbox.enqueue(
                    kind=NotificationKind.ORDER_FAILED,
                    payload={
                        "trade_id": trade.id,
                        "symbol": trade.symbol,
                        "side": trade.side.value,
                        "reasons": warnings,
                    },
                    dedupe_key=f"entry_failed:{trade.id}",
                    correlation_id=trade.correlation_id,
                )
            if notes:
                trade.notes = "; ".join(notes)[:2000]

            log.info(
                "execute.entries_placed",
                trade_id=trade.id,
                symbol=trade.symbol,
                side=trade.side.value,
                placed=placed,
                of=total,
                status=trade.status.value,
                qty=str(trade.planned_qty),
                stop=str(trade.sl_price),
                sl_confirmed=trade.sl_confirmed,
            )
            return ExecutionOutcome(
                account_id=trade.exchange_account_id,
                status=trade.status,
                trade_id=trade.id,
                detail=f"{placed} of {total} entry orders placed",
                warnings=tuple(notes),
            )

    async def _announce_denial(
        self, uow: UnitOfWork, trade: Trade, denial: Denial, account_label: str
    ) -> None:
        await uow.outbox.enqueue(
            kind=NotificationKind.SIGNAL_DENIED,
            payload={
                "trade_id": trade.id,
                "account": account_label,
                "symbol": trade.symbol,
                "side": trade.side.value,
                "reason": denial.code.value,
                "message_fa": denial.message(),
                "details": _stringify(denial.detail),
            },
            dedupe_key=f"denied:{trade.id}",
            correlation_id=trade.correlation_id,
        )

    # -------------------------------------------------------------- helpers

    async def _routes_for(
        self, uow: UnitOfWork, signal: ParsedSignal
    ) -> tuple[list[ResolvedRoute], RouteDenial | None]:
        """Where this signal goes, and the reason when it goes nowhere.

        A list, though today's settings chain resolves a channel to exactly one
        account. Fanning one signal out across several accounts is a data change
        -- more routing rows -- and writing the loop now means it will not be a
        rewrite of the executor when that happens.

        **Returns the denial rather than writing it.** It used to assign
        ``signal.route_denial_code`` here, on a row belonging to the caller's
        read-only session -- the one whose docstring says it always rolls back.
        The reason reached the database exactly never. Returning it makes where
        it gets committed the caller's problem, which is where it is visible.
        """
        raw = await uow.messages.get(signal.raw_message_id)
        if raw is None:
            return [], RouteDenial("no_channel", "the message this signal came from is gone")
        route = await uow.routing.resolve(raw.channel_id)
        if isinstance(route, RouteDenial):
            log.info(
                "execute.not_routed",
                parsed_signal_id=signal.id,
                channel_id=raw.channel_id,
                code=route.code,
                detail=route.detail,
            )
            return [], route
        return [route], None

    @staticmethod
    def _skipped(route: ResolvedRoute, detail: str) -> ExecutionOutcome:
        log.warning("execute.skipped", account_id=route.exchange_account_id, detail=detail)
        return ExecutionOutcome(
            account_id=route.exchange_account_id, status=TradeStatus.ERROR, detail=detail
        )


# ---------------------------------------------------------------------------
# Free functions
# ---------------------------------------------------------------------------


def _why(outcome: ExecutionOutcome) -> str:
    """Which of the post-routing codes fits this outcome.

    Three of them, because they send the owner to three different places: an
    account to look at, a venue to wait for, and a signal that could not be
    turned into a plan. The detail carries the specifics; this decides the
    sentence.
    """
    if outcome.denial is not None and outcome.denial.code is DenyCode.NOT_ACTIONABLE:
        return "not_actionable"
    if "venue" in outcome.detail or "adapter" in outcome.detail:
        return "venue_unreachable"
    return "account_unavailable"


def _mode_for(environment: Environment) -> TradeMode:
    """Live only when the money is.

    A demo account settles in play currency and belongs with paper in every
    report, however real the venue's matching engine is.
    """
    return TradeMode.LIVE if environment is Environment.LIVE else TradeMode.PAPER


def _profile_facts(profile: RiskProfile, risk: RiskSettings, route: ResolvedRoute) -> _Profile:
    """Read a profile row out into values, including its half of the snapshot.

    Built here, inside the transaction that loaded the row, because
    ``trade.risk_profile_snapshot`` is what makes a historical report survive
    the owner editing a profile -- and a snapshot assembled later from a
    detached row is a snapshot of whatever that row reloaded as.
    """
    return _Profile(
        id=int(profile.id),
        name=profile.name,
        margin_mode=profile.margin_mode,
        entry_order_type=profile.order_type,
        timezone=profile.timezone,
        expiration_minutes=profile.signal_expiration_minutes,
        leverage=profile.leverage,
        snapshot={
            "profile": {
                "id": int(profile.id),
                "name": profile.name,
                "risk_mode": profile.risk_mode.value,
                "risk_value": str(profile.risk_value),
                "size_multiplier": str(route.size_multiplier),
                "effective_risk_value": str(risk.risk_value),
                # These three explain the final leverage in ``plan``.  They
                # were applied but not snapshotted, so a historical 3x order
                # could not tell support whether 3 came from the signal, the
                # fallback, or a ceiling the owner later changed.
                "leverage_mode": profile.leverage_mode.value,
                "leverage": profile.leverage,
                "max_leverage": profile.max_leverage,
                "margin_mode": profile.margin_mode.value,
                "tp_count": profile.tp_count,
                "tp_shares": [str(share) for share in profile.tp_shares],
                "trailing_enabled": profile.trailing_enabled,
                "trailing_rules": profile.trailing_rules,
                "on_unprotected": profile.on_unprotected.value,
                "signal_expiration_minutes": profile.signal_expiration_minutes,
                "on_edit": profile.on_edit.value,
            },
            "route": {
                "channel_id": route.channel_id,
                "mode": route.mode.value,
                "exchange_account_id": route.exchange_account_id,
                "inverted": route.invert_side,
            },
        },
    )


def _snapshot(inputs: _Inputs, *, plan: TradePlan | None) -> dict[str, Any]:
    """What the settings and the market said at decision time, frozen on the trade.

    Without this, editing a risk profile silently rewrites the meaning of every
    trade already taken under the old one, and a report about last month becomes
    a report about this month's settings applied to last month's prices.
    """
    return {
        **inputs.profile.snapshot,
        "execution": {
            "entry_seq": inputs.entry_seq,
            "entry_total": inputs.entry_total,
            "risk_share_of_signal": str(inputs.risk.risk_value),
        },
        "market": {
            "mark_price": str(inputs.mark_price),
            "tick_size": str(inputs.spec.tick_size),
            "step_size": str(inputs.spec.step_size),
            "contract_size": str(inputs.spec.contract_size),
            "min_notional": str(inputs.spec.min_notional),
        },
        "plan": plan.as_dict() if plan is not None else None,
    }


def _stringify(details: Any) -> dict[str, str]:
    """Denial details reach JSONB, which carries no Decimals."""
    if not isinstance(details, dict):
        return {}
    return {str(key): str(value) for key, value in details.items()}


def _jsonable(raw: Any) -> dict[str, Any] | None:
    """Venue payloads carry Decimals; JSONB does not."""
    if not isinstance(raw, dict):
        return None
    return {
        str(key): str(value) if isinstance(value, Decimal) else value for key, value in raw.items()
    }


__all__ = ["ExecutionOutcome", "Executor"]
