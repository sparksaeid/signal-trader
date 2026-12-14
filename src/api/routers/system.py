"""``/system`` -- the dashboard, and the two switches that stop trading.

The read is a projection of :func:`~src.reporting.queries.status_snapshot`,
which phase 6 built for the bot and explicitly left here to be reused. The
writes are the same rows the bot's ``/kill`` and ``/pause`` touch and the same
rows ``scripts/kill_switch.py`` touches -- **one switch, three ways to press
it**, because a kill switch with two implementations is a kill switch that is
engaged in one place and not the other.

Every mutation writes an audit row and enqueues a notification in the *same*
transaction as the change. That is not ceremony: the owner pressing stop from
the app and the owner reading "stopped" on their phone must not be able to
disagree, and the outbox is what makes them one fact.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Request, Response, status

from src.api.deps import ClaimsDep, ReadDep, SettingsDep, UowFactoryDep, WriteDep
from src.api.errors import ApiError, ErrorCode
from src.api.schemas.system import (
    AccountToday,
    ArmRequest,
    KillSwitchRequest,
    OpenPosition,
    PauseRequest,
    SystemState,
)
from src.config.logging import get_logger
from src.config.timezones import DEFAULT_TIMEZONE
from src.domain.enums import AuditActor, Language, NotificationKind
from src.reporting.queries import StatusSnapshot, status_snapshot
from src.trading.marks import Mark, Marks

log = get_logger(__name__)

router = APIRouter(prefix="/system", tags=["system"])

#: The longest a soft pause may run. Beyond a day it is not a pause, it is a
#: decision, and the kill switch is the honest way to express one -- it survives
#: a restart and says who engaged it.
MAX_PAUSE_HOURS = 24


def _price_of(mark: Mark | None) -> Decimal | None:
    return mark.price if mark is not None else None


def _upnl_of(mark: Mark | None) -> Decimal | None:
    return mark.unrealized_pnl if mark is not None else None


def _source_of(mark: Mark | None) -> str | None:
    return mark.source if mark is not None else None


def _live_enabled(settings: object, snapshot: StatusSnapshot) -> bool:
    """Both gates, and it takes both.

    Deployment configuration is the outer one and the owner's arm is the inner.
    Reporting only the configuration -- which is what this did -- told the client
    real money was reachable on a box where the owner had never armed it, and the
    live badge on the dashboard said so.
    """
    configured = bool(getattr(getattr(settings, "trading", None), "live_enabled", False))
    return configured and snapshot.live_trading_armed


def _project(
    snapshot: StatusSnapshot,
    *,
    timezone: str,
    live_enabled: bool,
    marks: Marks | None = None,
) -> SystemState:
    """Snapshot values -> wire values. No queries, no rows, and no venue calls.

    ``marks`` is the cache the positions stream fills. Reading it costs nothing
    and means a screen opening cold shows a price immediately, rather than blank
    tiles until the first websocket frame happens to arrive. A stale entry comes
    back as ``None``, so the client shows realized only instead of a number from
    four minutes ago -- which is the reading somebody would act on.
    """

    def mark_for(line: Any) -> Mark | None:
        if marks is None:
            return None
        # The trade id is the position's own mark. A stream frame that arrived
        # before the poll may only have the symbol; fall back to it rather than
        # showing no price at all.
        return marks.fresh(line.trade_id) or marks.fresh(line.symbol)

    return SystemState(
        generated_at=snapshot.generated_at,
        trading_allowed=snapshot.trading_allowed,
        kill_switch=snapshot.kill_switch,
        kill_reason=snapshot.kill_reason,
        kill_by=snapshot.kill_by,
        paused_until=snapshot.paused_until,
        accounts=tuple(
            AccountToday(
                account_id=line.account_id,
                label=line.label,
                environment=line.environment,
                health=line.health,
                open_positions=line.open_positions,
                trades_today=line.trades_today,
                tp_today=line.tp_today,
                sl_today=line.sl_today,
                realized_pnl_today=line.realized_pnl_today,
                fees_today=line.fees_today,
            )
            for line in snapshot.accounts
        ),
        positions=tuple(
            OpenPosition(
                trade_id=line.trade_id,
                symbol=line.symbol,
                mark=_price_of(mark_for(line)),
                price_source=_source_of(mark_for(line)),
                unrealized_pnl=_upnl_of(mark_for(line)),
                side=line.side,
                status=line.status,
                qty=line.qty,
                avg_entry=line.avg_entry,
                stop=line.stop,
                trailed=line.trailed,
                protected=line.protected,
                targets_done=line.targets_done,
                targets_total=line.targets_total,
                account_id=line.account_id,
                leverage=line.leverage,
            )
            for line in snapshot.positions
        ),
        channels_trading=snapshot.channels_trading,
        channels_monitoring=snapshot.channels_monitoring,
        channels_total=snapshot.channels_total,
        pending_notifications=snapshot.pending_notifications,
        timezone=timezone,
        live_trading_enabled=live_enabled,
    )


@router.get("/state", response_model=SystemState)
async def read_state(
    request: Request,
    _claims: ClaimsDep,
    uow: ReadDep,
    factory: UowFactoryDep,
    settings: SettingsDep,
    response: Response,
) -> SystemState:
    """Everything the dashboard renders.

    ``no-store`` because it carries balances and open positions. A cached
    dashboard is worse than a slow one: it shows a position that is closed, and
    the owner acts on it.
    """
    response.headers["Cache-Control"] = "no-store"

    owner = await uow.owners.get(uow.owner_id)
    timezone = owner.timezone if owner is not None else DEFAULT_TIMEZONE
    snapshot = await status_snapshot(factory, uow=uow)
    return _project(
        snapshot,
        timezone=timezone,
        live_enabled=_live_enabled(settings, snapshot),
        marks=getattr(request.app.state, "marks", None),
    )


@router.post("/kill-switch", response_model=SystemState, status_code=status.HTTP_200_OK)
async def set_kill_switch(
    body: KillSwitchRequest,
    claims: ClaimsDep,
    uow: WriteDep,
    factory: UowFactoryDep,
    settings: SettingsDep,
    response: Response,
) -> SystemState:
    """Stop all new trading, or release it.

    **Open positions are untouched and stay managed.** The watchdog still
    replaces a missing stop, the reconciler still agrees with the venue, and the
    trailing engine still moves a stop when a target fills. Engaging this refuses
    *new* trades; it is not an exit, and a button that closed everything would be
    a different and far more dangerous button.
    """
    response.headers["Cache-Control"] = "no-store"
    state = await uow.system.get()
    was = state.kill_switch_engaged

    if body.engaged:
        reason = (body.reason or "").strip() or "engaged from the Mini App"
        await uow.system.engage_kill_switch(reason=reason, by="owner")
    else:
        await uow.system.release_kill_switch()
        reason = None

    if was != body.engaged:
        await uow.audit.record(
            actor=AuditActor.OWNER,
            action="kill_switch.engaged" if body.engaged else "kill_switch.released",
            entity_type="system_state",
            entity_id=1,
            after={"engaged": body.engaged, "reason": reason, "by": "owner"},
        )
        await uow.outbox.enqueue(
            kind=NotificationKind.KILL_SWITCH,
            payload={"engaged": body.engaged, "reason": reason, "by": "owner"},
        )
        log.info("api.kill_switch", engaged=body.engaged, owner_id=claims.owner_id)

    owner = await uow.owners.get(uow.owner_id)
    timezone = owner.timezone if owner is not None else DEFAULT_TIMEZONE
    # Flush first, then read through the *same* transaction: the write has not
    # committed, so a second one would answer with the state from before it.
    await uow.flush()
    snapshot = await status_snapshot(factory, uow=uow)
    return _project(snapshot, timezone=timezone, live_enabled=_live_enabled(settings, snapshot))


@router.post("/pause", response_model=SystemState)
async def pause(
    body: PauseRequest,
    _claims: ClaimsDep,
    uow: WriteDep,
    factory: UowFactoryDep,
    settings: SettingsDep,
    response: Response,
) -> SystemState:
    """Hold off new trades for a while, then resume by itself.

    Bounded at a day. A pause longer than that is a decision rather than a
    breather, and the kill switch is the honest way to express one: it survives a
    restart, it records who engaged it, and it does not quietly expire while
    nobody is looking.
    """
    response.headers["Cache-Control"] = "no-store"

    if body.hours < 0 or body.hours > MAX_PAUSE_HOURS:
        raise ApiError(
            ErrorCode.VALIDATION_FAILED,
            field="hours",
            min=0,
            max=MAX_PAUSE_HOURS,
            detail_hint="use the kill switch for anything longer",
        )

    until = dt.datetime.now(dt.UTC) + dt.timedelta(hours=body.hours)
    await uow.system.pause_until(until)
    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="pause.set" if body.hours else "pause.cleared",
        entity_type="system_state",
        entity_id=1,
        after={"hours": body.hours, "until": until.isoformat() if body.hours else None},
    )
    log.info("api.pause", hours=body.hours)

    owner = await uow.owners.get(uow.owner_id)
    timezone = owner.timezone if owner is not None else DEFAULT_TIMEZONE
    # Flush first, then read through the *same* transaction: the write has not
    # committed, so a second one would answer with the state from before it.
    await uow.flush()
    snapshot = await status_snapshot(factory, uow=uow)
    return _project(snapshot, timezone=timezone, live_enabled=_live_enabled(settings, snapshot))


@router.post("/live-trading", response_model=SystemState)
async def arm_live_trading(
    body: ArmRequest,
    _claims: ClaimsDep,
    uow: WriteDep,
    factory: UowFactoryDep,
    settings: SettingsDep,
    response: Response,
) -> SystemState:
    """Arm or disarm real money.

    **The Mini App's hold-to-arm control wrote nothing before this existed.** It
    was `useState(false)`: it lit up, it toasted, and the next signal traded or
    did not trade exactly as it would have anyway -- the most dangerous kind of
    broken control, because it reports a safety state it does not hold.

    Two gates, and this is only one of them. The other is
    `TRADING__LIVE_ENABLED` in the deployment's configuration, which needs a
    restart and belongs to whoever runs the box; arming here cannot override it.
    A refusal when the deployment forbids live trading is better than an arm the
    owner believes in.

    Disarming does not touch open positions. They have stops at the venue, and
    closing them at market because a settings screen changed is a worse outcome
    than letting them run to the exit they already have.
    """
    response.headers["Cache-Control"] = "no-store"

    if body.armed and not settings.trading.live_enabled:
        # Said as what it is. The code's own sentence is "the request data is
        # not valid", which on a hold-to-arm button reads as a broken app --
        # the real answer is that this server's configuration forbids live
        # trading, and only whoever runs the server can change that.
        raise ApiError(
            ErrorCode.VALIDATION_FAILED,
            field="armed",
            detail_hint="live trading is disabled for this deployment",
            messages={
                Language.FA: (
                    "معامله‌ی واقعی در تنظیمات این سرور خاموش است؛ "
                    "تا مدیر سرور آن را روشن نکند، مسلح کردن ممکن نیست."
                ),
                Language.EN: (
                    "Live trading is switched off in this server's configuration; "
                    "it cannot be armed until whoever runs the server turns it on."
                ),
            },
        )

    await uow.system.arm_live_trading(body.armed)
    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="live_trading.armed" if body.armed else "live_trading.disarmed",
        entity_type="system_state",
        entity_id=1,
        after={"armed": body.armed},
    )
    log.info("api.live_trading", armed=body.armed)

    owner = await uow.owners.get(uow.owner_id)
    timezone = owner.timezone if owner is not None else DEFAULT_TIMEZONE
    await uow.flush()
    snapshot = await status_snapshot(factory, uow=uow)
    return _project(snapshot, timezone=timezone, live_enabled=_live_enabled(settings, snapshot))
