"""``/channels``, ``/routes``, ``/risk-profiles`` -- the settings tab.

One router for three resources because they are one screen and one decision:
which channels are watched, where each one's signals go, and under what rules.
Splitting them across three modules would put the routing matrix -- which is
about both of the others -- in whichever of them was written first.

**Mode resolution happens here, not in the client.** ``channel.mode`` is
nullable and means "inherit"; ``resolve_mode`` applies the owner's defaults
underneath it. Sending only the column would show ``null`` where the owner needs
to read "monitoring"; sending only the resolved value would make "inherit"
impossible to choose. Both travel, and the function that reconciles them is the
same one the router resolver uses at trade time -- so the screen cannot disagree
with what actually happens to a signal.

**The dialog list is deliberately not filtered.** A chat already being watched
is shown, marked. Hiding it would mean the list in the app and the list in
Telegram do not match, and the owner would go looking for a channel that is
right there.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Request, Response, status

from src.api.deps import ClaimsDep, ReadDep, WriteDep
from src.api.errors import ApiError, ErrorCode
from src.api.schemas.config import (
    ChannelCreate,
    ChannelOut,
    ChannelUpdate,
    DialogOut,
    NotificationPrefs,
    NotificationPrefsUpdate,
    OwnerDefaultsOut,
    OwnerDefaultsUpdate,
    RiskProfileOut,
    RiskProfileUpdate,
    RouteOut,
    RouteUpsert,
)
from src.billing.service import entitlements_of
from src.config.logging import get_logger
from src.db.models.channel import Channel, ChannelAccountRouting
from src.db.models.risk_profile import RiskProfile
from src.db.uow import UnitOfWork
from src.domain.enums import SILENCEABLE, AuditActor, Language
from src.domain.profile_edit import companion_changes
from src.ingestion.channels import AddChannelError, apply_to, from_entity, resolve
from src.ingestion.identity import bare_chat_id
from src.reporting.queries import _UntouchedDefaults
from src.trading.routing import resolve_mode, resolve_parallel

log = get_logger(__name__)

router = APIRouter(tags=["settings"])


async def _defaults(uow: UnitOfWork) -> Any:
    """The owner's defaults, or what an owner who set none resolves to.

    Reading must not write, and ``OwnerDefaultsRepository.ensure`` inserts --
    which is why ``reporting.queries`` already carries the stand-in this reuses.
    """
    return await uow.defaults.get(uow.owner_id) or _UntouchedDefaults()


def _defaults_out(defaults: Any) -> OwnerDefaultsOut:
    return OwnerDefaultsOut(
        default_channel_mode=defaults.default_channel_mode,
        monitoring_account_id=getattr(defaults, "monitoring_account_id", None),
        trading_account_id=getattr(defaults, "trading_account_id", None),
        default_risk_profile_id=getattr(defaults, "default_risk_profile_id", None),
        default_size_multiplier=getattr(defaults, "default_size_multiplier", Decimal(1)),
        allow_parallel_same_symbol=bool(getattr(defaults, "allow_parallel_same_symbol", False)),
    )


def _channel_out(channel: Any, defaults: Any, activity: tuple[int, int] = (0, 0)) -> ChannelOut:
    # Counted from the message and signal rows. `channel.stats` was read here
    # and never written anywhere, so every channel said "0 signals".
    messages_seen, signals_parsed = activity
    return ChannelOut(
        channel_id=int(channel.id),
        tg_chat_id=channel.tg_chat_id,
        title=channel.title or f"#{int(channel.id)}",
        username=channel.username,
        kind=channel.kind,
        is_private=bool(channel.is_private),
        is_enabled=bool(channel.is_enabled),
        language=channel.language,
        mode=channel.mode,
        effective_mode=resolve_mode(channel, defaults),
        risk_profile_id=channel.risk_profile_id,
        monitoring_account_id=channel.monitoring_account_id,
        trading_account_id=channel.trading_account_id,
        allow_parallel_same_symbol=getattr(channel, "allow_parallel_same_symbol", None),
        effective_allow_parallel_same_symbol=resolve_parallel(channel, defaults),
        messages_seen=messages_seen,
        signals_parsed=signals_parsed,
        created_at=channel.created_at,
    )


# ------------------------------------------------------------------ channels


@router.get("/channels", response_model=list[ChannelOut])
async def list_channels(_claims: ClaimsDep, uow: ReadDep) -> list[ChannelOut]:
    """Every channel, including the disabled ones.

    A disabled channel is what the owner came here to re-enable.
    """
    defaults = await _defaults(uow)
    rows = await uow.channels.list_all()
    activity = await uow.channels.activity()
    return [
        _channel_out(row, defaults, activity.get(int(row.id), (0, 0)))
        for row in sorted(rows, key=lambda c: int(c.id))
    ]


def _listener(request: Request, owner_id: int | None = None) -> Any:
    """The Telegram session, or a clean refusal.

    Multi-tenant: the listener belongs to one owner and lives in the tenant
    supervisor. The single-tenant ``app.state.listener`` remains as the preview
    fallback, because the preview server has no supervisor and needs the same
    picker. A 503 saying "not running" is the honest answer -- an empty dialog
    list would read as "your account is in no channels", which is a different
    and alarming claim.
    """
    if owner_id is not None:
        supervisor = getattr(request.app.state, "tenant_supervisor", None)
        if supervisor is not None:
            listener = supervisor.listener_for(owner_id)
            if listener is not None:
                return listener
    listener = getattr(request.app.state, "listener", None)
    if listener is None:
        raise ApiError(ErrorCode.INTERNAL_ERROR, status_code=503, reason="telegram_not_running")
    return listener


@router.get("/dialogs", response_model=list[DialogOut])
async def list_dialogs(request: Request, _claims: ClaimsDep, uow: ReadDep) -> list[DialogOut]:
    """What the owner's Telegram account can read, for the tap-to-add list.

    **Typing a username is the fallback, not the route.** It invites typos, and
    a private channel has no username to type at all -- but it is in this list,
    because the account is already a member. That is the same reason the list
    is worth a Telegram round trip on a screen that otherwise only reads the
    database.

    Already-registered chats are marked rather than filtered out, so what the
    owner sees here matches what they see in Telegram.
    """
    listener = _listener(request, uow.owner_id)
    try:
        entities = await listener.dialogs()
    except RuntimeError as exc:
        raise ApiError(
            ErrorCode.TELEGRAM_ERROR, status_code=503, reason="telegram_not_connected"
        ) from exc

    # Folded to the bare form before comparing. A row written as -100… and a
    # dialog id read as the bare number are the same channel, and comparing the
    # two spellings is the silent failure src.ingestion.identity exists for.
    known = {bare_chat_id(row.tg_chat_id) for row in await uow.channels.list_all()}
    dialogs: list[DialogOut] = []
    for entity in entities:
        resolved = from_entity(entity)
        dialogs.append(
            DialogOut(
                tg_chat_id=resolved.tg_chat_id,
                title=resolved.title,
                username=resolved.username,
                kind=resolved.kind,
                is_private=resolved.is_private,
                already_added=resolved.tg_chat_id in known,
            )
        )
    # Unregistered first: the list exists to add things, and the ones already
    # added are the ones the owner is not looking for.
    dialogs.sort(key=lambda d: (d.already_added, d.title.casefold()))
    return dialogs


@router.post("/channels", response_model=ChannelOut, status_code=status.HTTP_201_CREATED)
async def add_channel(
    body: ChannelCreate, request: Request, _claims: ClaimsDep, uow: WriteDep
) -> ChannelOut:
    """Watch a channel.

    Resolved through Telegram rather than trusted from the client: the id in
    the request is one the client read from ``/dialogs``, and between then and
    now it can have been left, renamed, or been a different thing entirely. The
    resolution is :func:`src.ingestion.channels.resolve` -- the same function
    ``scripts/channels.py`` uses, so the two routes cannot disagree about what
    a channel is.

    **Adding one that is already watched is refused, in words.** It used to
    answer 201 and "channel added" a second time -- one row, but a picker whose
    list takes a Telegram round trip to refresh let the owner tap the same
    channel again before the "already added" mark arrived, and the client read
    the second success as a second copy of the channel (2026-09-16). Its
    settings are one tap away on the channel list; this endpoint only adds.
    """
    listener = _listener(request, uow.owner_id)
    entitlements = await entitlements_of(uow)
    if len(await uow.channels.list_all()) >= entitlements.max_channels:
        raise ApiError(ErrorCode.PLAN_LIMIT_REACHED, reason="max_channels")
    try:
        found = await resolve(listener, str(body.tg_chat_id))
    except AddChannelError as exc:
        raise ApiError(
            ErrorCode.VALIDATION_FAILED, status_code=422, reason=exc.code, detail=exc.detail
        ) from exc
    except RuntimeError as exc:
        raise ApiError(
            ErrorCode.TELEGRAM_ERROR, status_code=503, reason="telegram_not_connected"
        ) from exc

    existing = await uow.channels.get_by_tg_chat_id(found.tg_chat_id)
    if existing is not None:
        raise ApiError(
            ErrorCode.CONFLICT,
            reason="channel_already_added",
            channel_id=int(existing.id),
            messages={
                Language.FA: f"«{existing.title or found.title}» از قبل در فهرست کانال‌هاست؛ "
                "برای تغییر تنظیماتش روی آن در فهرست بزنید.",
                Language.EN: f"“{existing.title or found.title}” is already on your channel "
                "list; tap it there to change its settings.",
            },
        )
    channel = uow.channels.add(Channel(tg_chat_id=found.tg_chat_id))
    apply_to(channel, found)
    if body.mode is not None:
        channel.mode = body.mode
    await uow.flush()

    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="channel.added",
        entity_type="channel",
        entity_id=int(channel.id),
        after={"tg_chat_id": str(found.tg_chat_id), "title": found.title},
    )
    log.info("api.channel_added", channel_id=int(channel.id))
    activity = await uow.channels.activity()
    return _channel_out(channel, await _defaults(uow), activity.get(int(channel.id), (0, 0)))


@router.patch("/channels/{channel_id}", response_model=ChannelOut)
async def update_channel(
    channel_id: int, body: ChannelUpdate, _claims: ClaimsDep, uow: WriteDep
) -> ChannelOut:
    """Change how a channel is treated.

    Setting ``mode`` to ``null`` is meaningful -- it hands the decision back to
    the owner's default -- so it cannot be filtered out as "unset". Only fields
    the client actually sent are applied, which is what ``exclude_unset`` gives
    and what ``exclude_none`` would have taken away.
    """
    channel = await uow.channels.get(channel_id)
    if channel is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="channel", id=channel_id)

    changes = body.model_dump(exclude_unset=True)
    before = {key: getattr(channel, key) for key in changes}
    for key, value in changes.items():
        setattr(channel, key, value)

    if changes:
        await uow.audit.record(
            actor=AuditActor.OWNER,
            action="channel.updated",
            entity_type="channel",
            entity_id=channel_id,
            before={k: str(v) for k, v in before.items()},
            after={k: str(v) for k, v in changes.items()},
        )
        log.info("api.channel_updated", channel_id=channel_id, fields=sorted(changes))

    await uow.flush()
    activity = await uow.channels.activity()
    return _channel_out(channel, await _defaults(uow), activity.get(channel_id, (0, 0)))


@router.delete("/channels/{channel_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_channel(channel_id: int, _claims: ClaimsDep, uow: WriteDep) -> Response:
    """Stop watching a channel, and forget it.

    **What goes and what stays is decided by the schema, and it is decided
    correctly.** ``channel_account_routing`` and ``raw_message`` cascade -- the
    routes only ever described this channel, and the messages are a log of what
    it sent. ``trade.channel_id`` is ``ON DELETE SET NULL``, so **positions
    opened from this channel survive** and go on being managed; they simply stop
    naming where they came from. A trading system that deleted financial records
    because somebody tidied up a channel list would be indefensible.

    That is also why this is a real delete rather than a hidden flag. A disabled
    channel the owner cannot remove is a list that only grows, and "is_enabled"
    already exists for the case where they want to keep it and pause it.
    """
    channel = await uow.channels.get(channel_id)
    if channel is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="channel", id=channel_id)

    # Recorded before the row goes, because afterwards there is nothing to read
    # it from -- and "which channel was removed, and when" is exactly the
    # question asked later about a trade that has no channel any more.
    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="channel.deleted",
        entity_type="channel",
        entity_id=channel_id,
        before={
            "title": str(channel.title),
            "tg_chat_id": str(channel.tg_chat_id),
            # The counters live in the `stats` JSON, not as columns.
            **{key: str(value) for key, value in (channel.stats or {}).items()},
        },
        after={},
    )
    await uow.channels.delete(channel)
    await uow.flush()
    log.info("api.channel_deleted", channel_id=channel_id, title=channel.title)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/channels/{channel_id}/risk-profile",
    response_model=RiskProfileOut,
    status_code=status.HTTP_201_CREATED,
)
async def detach_channel_rules(
    channel_id: int, _claims: ClaimsDep, uow: WriteDep
) -> RiskProfileOut:
    """Give this channel its own rules, starting from the ones it follows now.

    **Cloned, not blank.** A channel switched to its own settings should open on
    what it was already doing -- otherwise "use separate settings" is a button
    that silently changes every rule at once, which is the opposite of what
    somebody reaching for it wants. They then edit from a known position.

    Idempotent: a channel that already has its own profile gets that profile
    back rather than a second one. Switching back to the defaults is
    ``PATCH /channels/{id}`` with ``risk_profile_id: null``, and the row is left
    behind on purpose -- toggling away and back restores what the owner had
    rather than discarding it.
    """
    channel = await uow.channels.get(channel_id)
    if channel is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="channel", id=channel_id)

    if channel.risk_profile_id is not None:
        existing = await uow.risk_profiles.get(int(channel.risk_profile_id))
        if existing is not None:
            return _profile_out(existing)

    # Switching back to the defaults leaves the row behind, so a channel coming
    # back finds its old settings rather than a fresh clone -- and, since
    # `uq_risk_profile_owner_id_name` makes the name unique per owner, a second
    # clone under the same name would not have been possible anyway. The test
    # for the round trip is what surfaced that.
    name = f"{channel.title or channel_id}"
    kept = await uow.risk_profiles.get_by_name(name)
    if kept is not None:
        channel.risk_profile_id = int(kept.id)
        await uow.flush()
        return _profile_out(kept)

    source = await uow.risk_profiles.get_default()
    if source is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="risk_profile", id=0)

    clone = RiskProfile(
        owner_id=source.owner_id,
        # Named after the channel because this profile has exactly one user and
        # naming it anything else makes the profile list unreadable the moment
        # there are three.
        name=name,
        is_default=False,
        **{
            column.key: getattr(source, column.key)
            for column in RiskProfile.__table__.columns
            if column.key
            not in {"id", "owner_id", "name", "is_default", "created_at", "updated_at"}
        },
    )
    uow.risk_profiles.add(clone)
    await uow.session.flush()
    channel.risk_profile_id = int(clone.id)

    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="channel.rules_detached",
        entity_type="channel",
        entity_id=channel_id,
        before={"risk_profile_id": "None"},
        after={"risk_profile_id": str(clone.id)},
    )
    log.info("api.channel_rules_detached", channel_id=channel_id, profile_id=int(clone.id))
    await uow.flush()
    return _profile_out(clone)


# ------------------------------------------------------------------ defaults


@router.get("/defaults", response_model=OwnerDefaultsOut)
async def read_defaults(_claims: ClaimsDep, uow: ReadDep) -> OwnerDefaultsOut:
    """What a newly-added channel inherits.

    The tail of every resolution chain -- ``routing row -> channel -> here`` --
    and until now it had no endpoint, so the answer to "which account does the
    channel I just added actually trade on?" lived only in the database.
    """
    defaults = await _defaults(uow)
    return _defaults_out(defaults)


@router.patch("/defaults", response_model=OwnerDefaultsOut)
async def update_defaults(
    body: OwnerDefaultsUpdate, claims: ClaimsDep, uow: WriteDep
) -> OwnerDefaultsOut:
    """Change what new channels inherit, and what an override falls back to.

    **Nothing is copied onto existing channels**, which is the whole point of
    the chain: a channel that stores ``NULL`` resolves down to these values, so
    changing one here changes every channel that never overrode it. The
    reference project copied its defaults onto each channel at insert time,
    which made "default" mean "the value that happened to be set the day this
    was added" and made "reset to default" an operation that could not exist.
    """
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return _defaults_out(await _defaults(uow))

    before = await _defaults(uow)
    snapshot = {key: getattr(before, key, None) for key in changes}
    defaults = await uow.defaults.update(claims.owner_id, **changes)

    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="owner_defaults.updated",
        entity_type="owner_defaults",
        entity_id=int(claims.owner_id),
        before={k: str(v) for k, v in snapshot.items()},
        after={k: str(v) for k, v in changes.items()},
    )
    log.info("api.defaults_updated", fields=sorted(changes))
    await uow.flush()
    return _defaults_out(defaults)


# -------------------------------------------------------------------- routes


@router.get("/routes", response_model=list[RouteOut])
async def list_routes(_claims: ClaimsDep, uow: ReadDep) -> list[RouteOut]:
    """The channel × account matrix.

    One signal produces one trade per enabled row here, which is why this is a
    table rather than a field on either side.
    """
    labels = {int(a.id): a.label for a in await uow.accounts.list_all()}
    rows = await uow.routes.list_all()
    return [
        RouteOut(
            route_id=int(row.id),
            channel_id=int(row.channel_id),
            account_id=int(row.exchange_account_id),
            account_label=labels.get(int(row.exchange_account_id), "?"),
            is_enabled=bool(row.is_enabled),
            risk_profile_id=row.risk_profile_id,
            size_multiplier=row.size_multiplier,
            invert_side=bool(row.invert_side),
        )
        for row in sorted(rows, key=lambda r: (int(r.channel_id), int(r.exchange_account_id)))
    ]


@router.put("/routes", response_model=RouteOut)
async def upsert_route(body: RouteUpsert, _claims: ClaimsDep, uow: WriteDep) -> RouteOut:
    """Set one cell of the matrix, creating it if it is not there.

    ``PUT`` on the collection rather than ``POST``/``PATCH`` on an id, because
    the client is expressing a *cell* -- "this channel, this account, on" -- and
    it should not have to know whether a row already exists to say so.
    """
    channel = await uow.channels.get(body.channel_id)
    if channel is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="channel", id=body.channel_id)
    account = await uow.accounts.get(body.account_id)
    if account is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="account", id=body.account_id)

    route = await uow.routes.get_pair(
        channel_id=body.channel_id, exchange_account_id=body.account_id
    )
    if route is None:
        route = ChannelAccountRouting(
            owner_id=uow.owner_id,
            channel_id=body.channel_id,
            exchange_account_id=body.account_id,
        )
        uow.routes.add(route)

    route.is_enabled = body.is_enabled
    if body.risk_profile_id is not None:
        route.risk_profile_id = body.risk_profile_id
    if body.size_multiplier is not None:
        route.size_multiplier = body.size_multiplier
    if body.invert_side is not None:
        route.invert_side = body.invert_side

    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="route.set",
        entity_type="channel_account_routing",
        entity_id=body.channel_id,
        after={
            "channel_id": body.channel_id,
            "account_id": body.account_id,
            "enabled": body.is_enabled,
        },
    )
    await uow.flush()

    return RouteOut(
        route_id=int(route.id),
        channel_id=int(route.channel_id),
        account_id=int(route.exchange_account_id),
        account_label=account.label,
        is_enabled=bool(route.is_enabled),
        risk_profile_id=route.risk_profile_id,
        size_multiplier=route.size_multiplier,
        invert_side=bool(route.invert_side),
    )


# ------------------------------------------------------------- risk profiles


# ------------------------------------------------------------- notifications


@router.get("/notifications", response_model=NotificationPrefs)
async def read_notification_prefs(
    _claims: ClaimsDep, uow: ReadDep, response: Response
) -> NotificationPrefs:
    """What is switched off, and what may be.

    The screen renders a switch only for a kind this endpoint says is
    silenceable, so the list of what cannot be muted lives in Python with the
    reason -- see ``SILENCEABLE`` in ``domain/enums``.
    """
    response.headers["Cache-Control"] = "no-store"
    defaults = await _defaults(uow)
    return NotificationPrefs(
        muted=tuple(getattr(defaults, "muted_notifications", None) or ()),
        silenceable=tuple(sorted(SILENCEABLE)),
    )


@router.put("/notifications", response_model=NotificationPrefs)
async def set_notification_prefs(
    body: NotificationPrefsUpdate, claims: ClaimsDep, uow: WriteDep
) -> NotificationPrefs:
    """Replace the muted set.

    **A kind that cannot be silenced is refused, not dropped.** Accepting the
    request and ignoring part of it would leave the owner with a switch that
    looks off and an alert that keeps arriving -- and the alerts in question are
    the ones that say a position has no stop or that the bot has stopped.
    """
    muted = tuple(dict.fromkeys(body.muted))
    forbidden = sorted(kind for kind in muted if kind not in SILENCEABLE)
    if forbidden:
        raise ApiError(
            ErrorCode.VALIDATION_FAILED,
            field="muted",
            detail=f"these cannot be switched off: {', '.join(forbidden)}",
        )

    defaults = await uow.defaults.update(claims.owner_id, muted_notifications=list(muted))
    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="notifications.updated",
        entity_type="owner_defaults",
        entity_id=claims.owner_id,
        after={"muted": ",".join(muted)},
    )
    log.info("api.notifications_updated", muted=list(muted))
    await uow.flush()
    return NotificationPrefs(
        muted=tuple(defaults.muted_notifications or ()),
        silenceable=tuple(sorted(SILENCEABLE)),
    )


# ------------------------------------------------------------- risk profiles


def _profile_out(row: Any) -> RiskProfileOut:
    """One profile row, flat.

    Extracted so the read and the write cannot drift: an endpoint that built its
    own response would be one deploy away from returning a field the list does
    not, and the client caches both under the same key.
    """
    return RiskProfileOut(
        profile_id=int(row.id),
        name=row.name,
        is_default=bool(row.is_default),
        risk_mode=row.risk_mode,
        risk_value=row.risk_value,
        max_risk_pct=row.max_risk_pct,
        on_insufficient_margin=row.on_insufficient_margin,
        max_margin_utilization_pct=row.max_margin_utilization_pct,
        leverage_mode=row.leverage_mode,
        leverage=row.leverage,
        max_leverage=row.max_leverage,
        margin_mode=row.margin_mode,
        tp_count=row.tp_count,
        tp_shares=tuple(row.tp_shares or ()),
        use_signal_sl=bool(row.use_signal_sl),
        use_signal_tp=bool(row.use_signal_tp),
        enter_without_target=bool(row.enter_without_target),
        default_sl_pct=row.default_sl_pct,
        default_tp_pct=row.default_tp_pct,
        default_sl_pips=row.default_sl_pips,
        default_tp_pips=row.default_tp_pips,
        default_tp_pcts=tuple(row.default_tp_pcts or ()),
        max_sl_distance_pct=row.max_sl_distance_pct,
        entry_mode=row.entry_mode,
        max_entries=row.max_entries,
        entry_allocation=tuple(row.entry_allocation or ()),
        order_type=row.order_type,
        slippage_bps=row.slippage_bps,
        trailing_enabled=bool(row.trailing_enabled),
        trailing_rules=tuple(row.trailing_rules or ()),
        daily_sl_limit=row.daily_sl_limit,
        daily_loss_usd_limit=row.daily_loss_usd_limit,
        daily_profit_target_usd=row.daily_profit_target_usd,
        max_open_positions=row.max_open_positions,
        max_open_positions_per_symbol=row.max_open_positions_per_symbol,
        max_total_notional_usd=row.max_total_notional_usd,
        max_position_notional_usd=row.max_position_notional_usd,
        min_notional_usd=row.min_notional_usd,
        cooldown_seconds_per_symbol=row.cooldown_seconds_per_symbol,
        on_unprotected=row.on_unprotected,
        side_filter=row.side_filter,
        on_edit=row.on_edit,
        signal_expiration_minutes=row.signal_expiration_minutes,
        max_signal_age_seconds=row.max_signal_age_seconds,
        trade_window_from=row.trade_window_from,
        trade_window_to=row.trade_window_to,
        trade_days=tuple(row.trade_days or ()),
        timezone=row.timezone,
        allow_symbols=tuple(row.allow_symbols or ()),
        block_symbols=tuple(row.block_symbols or ()),
    )


@router.get("/risk-profiles", response_model=list[RiskProfileOut])
async def list_profiles(
    _claims: ClaimsDep, uow: ReadDep, response: Response
) -> list[RiskProfileOut]:
    """Every profile, flat.

    Forty-odd fields each, because every one is a rule the owner is entitled to
    set. Anything left out here is a constant they cannot reach.
    """
    response.headers["Cache-Control"] = "no-store"
    rows = await uow.risk_profiles.list_all()
    return [_profile_out(row) for row in sorted(rows, key=lambda p: (not p.is_default, p.name))]


@router.patch("/risk-profiles/{profile_id}", response_model=RiskProfileOut)
async def update_profile(
    profile_id: int, body: RiskProfileUpdate, _claims: ClaimsDep, uow: WriteDep
) -> RiskProfileOut:
    """Change the rules a signal is sized and refused by.

    **This is the endpoint that makes the risk screen honest.** Until it existed
    the Mini App's gates sheet held its own defaults, edited them in component
    state and popped a "saved" toast on a button that wrote nothing -- so an
    owner could raise a notional cap, be told it had been saved, and be trading
    under the old one. A control that reports success it did not achieve is
    worse than one that is missing.

    **Only what was sent is applied**, the same ``exclude_unset`` rule the
    channel endpoint follows -- and here it also separates "leave the daily loss
    limit alone" from "remove it", which are different instructions that both
    arrive as an absent number otherwise.

    **The change lands on the profile, not on trades already open.** A trade
    carries ``risk_profile_snapshot`` from the moment it was sized, and nothing
    here rewrites it: a position opened under a 20x cap keeps explaining itself
    under that cap after the cap is lowered.
    """
    profile = await uow.risk_profiles.get(profile_id)
    if profile is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="risk_profile", id=profile_id)

    changes = body.model_dump(exclude_unset=True)
    if body.trailing_rules is not None:
        # JSONB, and money as strings: the interpreter reads Decimal(str(...)).
        changes["trailing_rules"] = [rule.as_rule() for rule in body.trailing_rules]

    # Two of this table's CHECKs span a pair of columns -- `max_leverage >=
    # leverage`, and `entry_allocation`'s length matching `max_entries` -- and
    # the gates sheet can reach one side of each and not the other. Lowering the
    # leverage *ceiling* to 2 on the seeded profile, which runs at 3, was one tap
    # from an IntegrityError escaping as a 500, on the screen whose whole job is
    # to make the rules feel safe to touch. Repaired rather than refused: see
    # `domain/profile_edit.py` for why a 422 here would name a step the owner has
    # no control to take.
    changes.update(
        companion_changes(
            {
                "leverage": profile.leverage,
                "max_leverage": profile.max_leverage,
                "entry_allocation": list(profile.entry_allocation or ()),
                "risk_mode": profile.risk_mode,
                "risk_value": profile.risk_value,
                "max_risk_pct": profile.max_risk_pct,
            },
            changes,
        )
    )

    before = {key: getattr(profile, key) for key in changes}
    for key, value in changes.items():
        setattr(profile, key, value)

    if changes:
        # Audited like every other owner mutation. These are the rules that
        # decide whether money moves, so "who widened the cap, and when" has to
        # be answerable later rather than reconstructed from behaviour.
        await uow.audit.record(
            actor=AuditActor.OWNER,
            action="risk_profile.updated",
            entity_type="risk_profile",
            entity_id=profile_id,
            before={k: str(v) for k, v in before.items()},
            after={k: str(v) for k, v in changes.items()},
        )
        log.info("api.risk_profile_updated", profile_id=profile_id, fields=sorted(changes))

    await uow.flush()
    return _profile_out(profile)
