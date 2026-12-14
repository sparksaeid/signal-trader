"""``/signals`` -- the tab that answers "why is there no trade".

A signal read correctly and refused by a gate is indistinguishable, from the
positions list, from a signal that never arrived. That difference is the reason
this screen exists, so the outcome per account is assembled here rather than
left for the client to infer from the absence of a trade.

**Three queries for a page, not three per row.** The signals, then their targets
and their trades in one pass each, indexed by signal id. A list that fetches a
signal's trades row by row is fifty round trips for fifty cards, and this is the
second-busiest tab.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Literal

from fastapi import APIRouter, Query, Response

from src.api.deps import ClaimsDep, ExecutorDep, LanguageDep, ReadDep
from src.api.errors import ApiError, ErrorCode
from src.api.schemas.base import Page
from src.api.schemas.signals import (
    SignalDetail,
    SignalOutcome,
    SignalSummary,
    TargetOut,
)
from src.config.logging import get_logger
from src.db.uow import UnitOfWork
from src.domain.enums import Language, TradeStatus, VenueKind
from src.notifications.denials import explain

log = get_logger(__name__)

router = APIRouter(prefix="/signals", tags=["signals"])


async def _context(uow: UnitOfWork) -> dict[int, str]:
    """Every channel this tenant owns, disabled ones included.

    **This used to list only enabled channels**, and a channel is routinely
    disabled while its owner edits its rules. The signals from it stay in the
    feed -- that is the point of the feed -- but the lookup missed and every
    card fell back to ``"?"``: a screen that says "a signal from nowhere" for a
    channel whose name is one row away. Naming a disabled channel is not a
    permission to trade it; the routing and gates still decide that.
    """
    return {int(c.id): (c.title or f"#{int(c.id)}") for c in await uow.channels.list_all()}


def _targets(rows: list[Any]) -> tuple[TargetOut, ...]:
    return tuple(
        TargetOut(seq=t.seq, kind=t.kind, price=t.price, price_hi=t.price_hi)
        for t in sorted(rows, key=lambda t: t.seq)
    )


def _display_pair(canonical: str | None) -> str | None:
    """``BTC/USDT:USDT`` as the pair an owner reads: ``BTC/USDT``."""
    return canonical.split(":", 1)[0] if canonical else None


def _display_broker(canonical: str | None) -> str | None:
    """The broker spelling of a canonical pair: ``XAU/USDT:USDT`` -> ``XAUUSD``.

    The MT5 adapter already resolves this at execution time; this is the same
    mapping for the card, so a signal routed to a broker does not read like a
    crypto perpetual. A USDT quote is the parser's spelling of a USD instrument
    on MT5 -- the terminal lists ``XAUUSD``, not ``XAUUSDT``.
    """
    pair = _display_pair(canonical)
    if not pair:
        return None
    base, separator, quote = pair.partition("/")
    if not separator:
        return pair
    return f"{base}{'USD' if quote.upper() == 'USDT' else quote}"


def _display_symbol(
    signal: Any,
    raw: Any,
    trades: list[Any],
    venues: dict[int, VenueKind],
    routes_by_channel: dict[int, list[Any]],
) -> str | None:
    """The symbol as the routed venue spells it.

    A trade is the best answer: its ``symbol`` is what the account actually
    traded. A card with no trade falls back to the channel's enabled routes; if
    they are all MT5, the canonical pair is converted to the broker's name.
    A mixed or crypto route keeps the pair, without the ``:USDT`` settle suffix
    that is an internal ccxt detail, not a symbol a person reads.
    """
    if trades:
        first = trades[0]
        if venues.get(int(first.exchange_account_id)) is VenueKind.MT5:
            symbol = str(first.symbol)
            if ":" in symbol:
                # A denied trade never reached the venue, so it has no broker
                # spelling. Do not show the internal ccxt settle suffix on a
                # broker card; the pair is the honest fallback.
                return _display_pair(symbol) or symbol
            return symbol
        return _display_pair(str(first.symbol))

    canonical = signal.symbol_canonical
    channel_id = int(raw.channel_id) if raw is not None else 0
    routes = routes_by_channel.get(channel_id, [])
    if routes and all(
        venues.get(int(route.exchange_account_id)) is VenueKind.MT5 for route in routes
    ):
        return _display_broker(canonical)
    return _display_pair(canonical) or signal.symbol_raw


def _summary(
    signal: Any,
    raw: Any,
    targets: list[Any],
    trades: list[Any],
    accounts: dict[int, str],
    venues: dict[int, VenueKind],
    channels: dict[int, str],
    routes_by_channel: dict[int, list[Any]],
    language: Language = Language.FA,
) -> SignalSummary:
    return SignalSummary(
        signal_id=int(signal.id),
        raw_message_id=int(signal.raw_message_id),
        channel_id=int(raw.channel_id) if raw is not None else 0,
        channel_title=channels.get(int(raw.channel_id), "?") if raw is not None else "?",
        signal_type=signal.signal_type,
        symbol=signal.symbol_canonical,
        symbol_display=_display_symbol(signal, raw, trades, venues, routes_by_channel),
        symbol_raw=signal.symbol_raw,
        side=signal.side,
        entry_type=signal.entry_type,
        stop_loss=signal.stop_loss,
        leverage_hint=signal.leverage_hint,
        targets=_targets(targets),
        confidence=signal.confidence,
        parser=signal.parser,
        language=signal.language,
        reject_reason=signal.reject_reason,
        route_denial_code=signal.route_denial_code,
        route_denial_detail=signal.route_denial_detail,
        raw_text=raw.text_body if raw is not None else None,
        posted_at=raw.posted_at if raw is not None else None,
        received_at=raw.received_at if raw is not None else signal.created_at,
        outcomes=tuple(
            SignalOutcome(
                account_id=int(t.exchange_account_id),
                account_label=accounts.get(int(t.exchange_account_id), "?"),
                trade_id=int(t.id),
                status=t.status,
                deny_code=t.deny_reason,
                deny_details=t.deny_details,
                deny_explanation=(
                    explain(t.deny_reason, t.deny_details, language) if t.deny_reason else None
                ),
                # A denied row never reached leverage application. Its model
                # column contains the profile fallback for schema consistency,
                # and exposing that as "applied" would recreate the exact 3x
                # lie this field exists to remove.
                applied_leverage=(int(t.leverage) if t.status is not TradeStatus.DENIED else None),
                filled_qty=t.filled_qty,
                avg_entry=t.avg_entry_price,
            )
            for t in trades
        ),
    )


@router.get("", response_model=Page[SignalSummary])
async def list_signals(
    _claims: ClaimsDep,
    uow: ReadDep,
    response: Response,
    language: LanguageDep,
    channel_id: int | None = Query(default=None),
    symbol: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
    kind: Literal["signals", "incomplete", "all"] = Query(default="signals"),
) -> Page[SignalSummary]:
    """The signals feed, newest first.

    ``kind=signals`` by default: messages the model read as a new position and
    the validator accepted, one card per Telegram post. The tab listed every
    parse of every post that *looked* like a signal -- results, chat, each
    edit of the same post -- and the client asked for signals only.
    """
    response.headers["Cache-Control"] = "no-store"

    rows = list(
        await uow.signals.page(
            channel_id=channel_id,
            symbol=symbol,
            limit=limit + 1,
            cursor=int(cursor) if cursor and cursor.isdigit() else None,
            kind=kind,
        )
    )
    more = len(rows) > limit
    rows = rows[:limit]
    if not rows:
        return Page[SignalSummary]()

    ids = [int(r.id) for r in rows]
    raws = {int(m.id): m for m in await uow.messages.by_ids([int(r.raw_message_id) for r in rows])}
    targets: dict[int, list[Any]] = defaultdict(list)
    for target in await uow.targets.for_signals(ids):
        targets[int(target.parsed_signal_id)].append(target)
    # A post's card carries what *any* revision of it did: the trade usually
    # belongs to the first revision, and the card shows the newest.
    posts = {
        int(signal.id): (int(raw.tg_chat_id), int(raw.tg_message_id))
        for signal in rows
        if (raw := raws.get(int(signal.raw_message_id))) is not None
    }
    revisions = await uow.signals.ids_by_post(set(posts.values())) if kind == "signals" else {}
    owner_of = {
        revision: signal_id
        for signal_id, post in posts.items()
        for revision in revisions.get(post, [signal_id])
    }
    trades: dict[int, list[Any]] = defaultdict(list)
    for trade in await uow.trades.for_signals(list(owner_of) or ids):
        # Nullable on the model, because a position the reconciler adopted from
        # the venue has no signal behind it. Such a trade cannot come back from
        # a query filtered by signal id, but the column says it might.
        if trade.parsed_signal_id is not None:
            card = owner_of.get(int(trade.parsed_signal_id), int(trade.parsed_signal_id))
            trades[card].append(trade)

    account_rows = list(await uow.accounts.list_enabled())
    accounts = {int(a.id): a.label for a in account_rows}
    venues = {int(a.id): a.venue_kind for a in account_rows}
    channels = await _context(uow)
    channel_ids = {int(raw.channel_id) for raw in raws.values() if raw is not None}
    routes_by_channel: dict[int, list[Any]] = defaultdict(list)
    for route in await uow.routes.for_channels(channel_ids):
        routes_by_channel[int(route.channel_id)].append(route)

    items = tuple(
        _summary(
            signal,
            raws.get(int(signal.raw_message_id)),
            targets[int(signal.id)],
            trades[int(signal.id)],
            accounts,
            venues,
            channels,
            routes_by_channel,
            language,
        )
        for signal in rows
    )
    return Page[SignalSummary](items=items, next_cursor=str(ids[-1]) if more else None)


@router.get("/{signal_id}", response_model=SignalDetail)
async def read_signal(
    signal_id: int, _claims: ClaimsDep, uow: ReadDep, response: Response, language: LanguageDep
) -> SignalDetail:
    """One signal, with what the model was asked and what it cost."""
    response.headers["Cache-Control"] = "no-store"

    signal = await uow.signals.get(signal_id)
    if signal is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="signal", id=signal_id)

    raw = await uow.messages.get(int(signal.raw_message_id))
    targets = list(await uow.signals.targets(signal_id))
    trades = list(await uow.trades.for_signals([signal_id]))
    account_rows = list(await uow.accounts.list_enabled())
    accounts = {int(a.id): a.label for a in account_rows}
    venues = {int(a.id): a.venue_kind for a in account_rows}
    channels = await _context(uow)
    routes_by_channel: dict[int, list[Any]] = defaultdict(list)
    if raw is not None:
        routes_by_channel[int(raw.channel_id)] = list(
            await uow.routes.for_channel(int(raw.channel_id))
        )

    base = _summary(
        signal,
        raw,
        targets,
        trades,
        accounts,
        venues,
        channels,
        routes_by_channel,
        language,
    )
    return SignalDetail(
        **base.model_dump(),
        llm_model=signal.llm_model,
        llm_latency_ms=signal.llm_latency_ms,
        llm_input_tokens=signal.llm_input_tokens,
        llm_output_tokens=signal.llm_output_tokens,
        llm_cost_usd=signal.llm_cost_usd,
        parser_version=signal.parser_version,
        raw_json=signal.raw_json,
        notes=signal.notes,
        correlation_id=raw.correlation_id if raw is not None else None,
    )


@router.post("/{signal_id}/execute", response_model=dict)
async def execute_again(
    signal_id: int,
    _claims: ClaimsDep,
    uow: ReadDep,
    executor: ExecutorDep,
    response: Response,
) -> dict[str, Any]:
    """Try this signal again, now.

    **Why it has to exist.** `ExecutionWorker` re-polls a signal that produced no
    trade for fifteen minutes and then stops. Every reason a signal reaches no
    account is a reason the owner can fix -- add a model, enable the account,
    arm live trading, put a symbol back on the allow list -- and most of them
    take longer than fifteen minutes to notice and fix. After that the signal was
    simply unreachable: the card said why, and there was nothing to do about it
    but ask the channel to post again.

    It re-runs the ordinary path rather than a special one, so every gate still
    applies -- including the age gate, which will refuse a signal that has since
    gone stale. That refusal is the right answer and it now has words.
    """
    response.headers["Cache-Control"] = "no-store"

    signal = await uow.signals.get(signal_id)
    if signal is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="signal", id=signal_id)

    # **Refused server-side, not only hidden client-side.** The card offers this
    # button only on a signal that reached no account, and an endpoint that
    # relies on the client having hidden it is the same defect as a control that
    # reports what it did not do -- from the other direction. A signal that
    # already produced a trade must not be able to produce a second one because
    # somebody replayed a request.
    if await uow.trades.for_signals([signal_id]):
        raise ApiError(
            ErrorCode.CONFLICT,
            signal_id=signal_id,
            reason="this signal already produced a trade",
        )

    outcomes = await executor.execute_signal(signal_id)
    log.info("api.signal_re_executed", signal_id=signal_id, outcomes=len(outcomes))
    return {
        "signal_id": signal_id,
        "outcomes": [
            {
                "account_id": outcome.account_id,
                "status": outcome.status.value,
                "trade_id": outcome.trade_id,
                "deny_code": outcome.denial.code.value if outcome.denial else None,
                "detail": outcome.detail,
            }
            for outcome in outcomes
        ],
    }
