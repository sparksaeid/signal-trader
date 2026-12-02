"""What the system is doing right now, as values.

``/status`` is the question the owner asks most often, and the honest answer to
it spans five tables: the kill switch, each account's health, today's counters,
every open position, and how many notifications are still queued. Assembling
that in a handler would put five queries and a dozen attribute reads inside a
Telegram callback; assembling it here means the same snapshot can answer the
Mini App's status endpoint in phase 7 without being written twice.

**Nothing here touches the network.** An unrealized P&L needs a mark price, and
a mark price is a call to the venue -- so it is deliberately absent rather than
quietly stale. What is reported is what the database knows, and the database
knows it because the reconciler agreed it with the venue.

**Nothing here returns a row.** Every value is copied out inside the transaction,
for the reason the executor learned the expensive way: an ORM instance read in
one transaction cannot be asked anything after that transaction closes.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal

from src.config.timezones import DEFAULT_TIMEZONE, ensure
from src.db.uow import UnitOfWork, UnitOfWorkFactory
from src.domain.enums import (
    ChannelMode,
    Environment,
    HealthStatus,
    LegKind,
    LegStatus,
    Side,
    TradeStatus,
)
from src.domain.money import ZERO
from src.trading.routing import resolve_mode


@dataclass(frozen=True, slots=True)
class AccountLine:
    """One exchange account, and what it has done today."""

    account_id: int
    label: str
    environment: Environment
    health: HealthStatus
    open_positions: int = 0
    trades_today: int = 0
    tp_today: int = 0
    sl_today: int = 0
    realized_pnl_today: Decimal = ZERO
    fees_today: Decimal = ZERO


@dataclass(frozen=True, slots=True)
class PositionLine:
    """One open position, as the owner would describe it."""

    trade_id: int
    symbol: str
    side: Side
    status: TradeStatus
    qty: Decimal
    avg_entry: Decimal | None = None
    stop: Decimal | None = None
    #: The stop has been moved from where it started -- usually to break-even or
    #: better. Worth a glyph of its own: it is the difference between a position
    #: that can still lose the planned amount and one that cannot.
    trailed: bool = False
    #: The venue has acknowledged the stop. False here is the single most
    #: important thing on this screen.
    protected: bool = False
    targets_done: int = 0
    targets_total: int = 0
    #: Whose position it is. The dashboard names the account on the card, and
    #: looked the name up by the *trade* id for want of this.
    account_id: int = 0
    #: What a percentage of the margin is measured against. Without it the
    #: dashboard printed the price move (-0.14%) beside the positions tab's return
    #: on margin (-0.45%) for the same position.
    leverage: int = 1


@dataclass(frozen=True, slots=True)
class StatusSnapshot:
    """Everything ``/status`` answers with."""

    generated_at: dt.datetime
    trading_allowed: bool
    kill_switch: bool = False
    kill_reason: str | None = None
    kill_by: str | None = None
    paused_until: dt.datetime | None = None
    accounts: tuple[AccountLine, ...] = ()
    positions: tuple[PositionLine, ...] = ()
    channels_trading: int = 0
    channels_monitoring: int = 0
    channels_total: int = 0
    pending_notifications: int = 0
    #: The owner's arm for real money. Half of the answer to "can this trade
    #: live"; the other half is deployment configuration, which the database
    #: does not know about and the API combines in.
    live_trading_armed: bool = False

    @property
    def has_unprotected_position(self) -> bool:
        """The one condition worth acting on before reading anything else."""
        return any(not position.protected for position in self.positions)


@dataclass
class _UntouchedDefaults:
    """What an owner who has never configured anything resolves to.

    Needed because reading the status must not write, and
    ``OwnerDefaultsRepository.ensure`` inserts. The values are the column
    defaults, so this agrees with the row that would have been created -- and
    ``MONITORING`` is the safe half of that agreement anyway.

    Mutable and un-slotted deliberately: ``OwnerRouting`` declares settable
    attributes, and a frozen dataclass does not satisfy that protocol.
    """

    default_channel_mode: ChannelMode = ChannelMode.MONITORING
    monitoring_account_id: int | None = None
    trading_account_id: int | None = None
    default_risk_profile_id: int | None = None
    default_size_multiplier: Decimal = Decimal(1)
    allow_parallel_same_symbol: bool = False


async def status_snapshot(
    uow_factory: UnitOfWorkFactory,
    *,
    now: dt.datetime | None = None,
    uow: UnitOfWork | None = None,
) -> StatusSnapshot:
    """Read the whole picture in one transaction.

    ``uow`` lets a caller that is already inside a transaction reuse it, and the
    Mini App needs that rather than wanting it. ``POST /system/kill-switch``
    writes the switch and then answers with the new state; opening a second
    transaction to read it would read the state from *before* the write, because
    the first one has not committed yet. The owner would press stop and be told
    trading is still allowed.

    The bot passes no ``uow`` and gets the old behaviour exactly.
    """
    moment = now or dt.datetime.now(dt.UTC)

    if uow is not None:
        return await _assemble(uow, moment)
    async with uow_factory.read_only() as own:
        return await _assemble(own, moment)


async def _assemble(uow: UnitOfWork, moment: dt.datetime) -> StatusSnapshot:
    """The body, with the transaction already open.

    Every value is still copied out before this returns -- the rule at the top of
    this module does not relax because the caller owns the session.
    """
    owner = await uow.owners.get(uow.owner_id)
    timezone = owner.timezone if owner is not None else DEFAULT_TIMEZONE
    # ``ensure`` rather than ``local_date``, and the difference is a thread hop.
    # Resolving a zone reads the tz database off disk -- once per zone, then
    # cached for the life of the process, but that first read happens on the
    # event loop and this is the first request the Mini App makes. The
    # composition root warms the owner's zone only when an exchange account
    # started, so on a box with none configured nothing has warmed it.
    zone = await ensure(timezone)
    today = moment.astimezone(zone).date()

    state = await uow.system.get()
    kill_switch = state.kill_switch_engaged
    kill_reason = state.kill_switch_reason
    kill_by = state.engaged_by
    paused_until = state.soft_pause_until
    trading_allowed = state.is_trading_allowed
    live_armed = state.live_trading_armed

    positions: list[PositionLine] = []
    open_per_account: dict[int, int] = {}
    for trade in await uow.trades.get_active():
        legs = list(await uow.trades.legs(int(trade.id)))
        targets = [leg for leg in legs if leg.kind is LegKind.TP]
        positions.append(
            PositionLine(
                trade_id=int(trade.id),
                symbol=trade.symbol,
                side=trade.side,
                status=trade.status,
                qty=trade.remaining_qty,
                avg_entry=trade.avg_entry_price,
                stop=trade.sl_price,
                trailed=(
                    trade.initial_sl_price is not None
                    and trade.sl_price is not None
                    and trade.sl_price != trade.initial_sl_price
                ),
                protected=bool(trade.sl_confirmed),
                targets_done=sum(1 for leg in targets if leg.status is LegStatus.FILLED),
                targets_total=len(targets),
                account_id=int(trade.exchange_account_id),
                leverage=int(trade.leverage),
            )
        )
        account_id = int(trade.exchange_account_id)
        open_per_account[account_id] = open_per_account.get(account_id, 0) + 1

    accounts: list[AccountLine] = []
    for account in await uow.accounts.list_enabled():
        account_id = int(account.id)
        stat = await uow.daily_stats.for_date(exchange_account_id=account_id, stat_date=today)
        accounts.append(
            AccountLine(
                account_id=account_id,
                label=account.label,
                environment=account.environment,
                health=account.health_status,
                open_positions=open_per_account.get(account_id, 0),
                trades_today=stat.trades_opened if stat else 0,
                tp_today=stat.tp_count if stat else 0,
                sl_today=stat.sl_count if stat else 0,
                realized_pnl_today=stat.realized_pnl_usd if stat else ZERO,
                fees_today=stat.fees_usd if stat else ZERO,
            )
        )

    defaults = await uow.defaults.get(uow.owner_id) or _UntouchedDefaults()
    channels = list(await uow.channels.list_enabled())
    modes = [resolve_mode(channel, defaults) for channel in channels]

    pending = await uow.outbox.count_pending()

    return StatusSnapshot(
        generated_at=moment,
        trading_allowed=trading_allowed,
        kill_switch=kill_switch,
        kill_reason=kill_reason,
        kill_by=kill_by,
        paused_until=paused_until,
        accounts=tuple(accounts),
        positions=tuple(positions),
        channels_trading=sum(1 for mode in modes if mode is ChannelMode.TRADING),
        channels_monitoring=sum(1 for mode in modes if mode is ChannelMode.MONITORING),
        channels_total=len(channels),
        pending_notifications=pending,
        live_trading_armed=live_armed,
    )


__all__ = ["AccountLine", "PositionLine", "StatusSnapshot", "status_snapshot"]
