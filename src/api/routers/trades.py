"""``/trades`` -- the positions tab, and the three things it can do to one.

**The list is one query plus two lookups, not one query per card.** A positions
list that resolves each trade's account label and channel title row by row is
fifty round trips to draw fifty cards, and the tab that renders it is the one
the owner opens most. Both are small, bounded tables; they are read once and
indexed in memory.

**The three actions go through :class:`~src.trading.closer.Closer`, unchanged.**
The bot's inline buttons already call it, and the rules that live there are not
API concerns to re-implement: that "close half" means half of what remains
rather than half of the original, that closing an amount which would leave an
untradeable remainder closes the lot instead, and that a stop on the wrong side
of the entry is refused because it would fire on arrival. A second
implementation of any of those is a second set of answers.

**A refusal from the venue is not a 500.** ``CloseResult.accepted`` false with a
sentence in ``detail`` is the venue or the state saying no, and the owner needs
to read that sentence -- so it becomes a 409 carrying the detail, never a
generic internal error.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, Query, Response

from src.api.deps import ClaimsDep, CloserDep, ReadDep
from src.api.errors import ApiError, ErrorCode
from src.api.schemas.base import Page
from src.api.schemas.trading import (
    CloseRequest,
    FillOut,
    LegOut,
    OrderOut,
    StopRequest,
    TargetRung,
    TradeDetail,
    TradeSummary,
)
from src.config.logging import get_logger
from src.db.uow import UnitOfWork
from src.domain.enums import (
    ACTIVE_TRADE_STATUSES,
    ExitReason,
    Language,
    LegKind,
    LegStatus,
    TradeStatus,
)
from src.domain.money import ZERO

log = get_logger(__name__)

router = APIRouter(prefix="/trades", tags=["trades"])

#: The segmented control's three buckets, mapped to the statuses underneath.
#: The client should not have to know that ``protection_failed`` is an open
#: position and ``expired`` is not.
BUCKETS: dict[str, frozenset[TradeStatus]] = {
    "open": frozenset(
        {
            TradeStatus.OPEN,
            TradeStatus.SCALING_OUT,
            TradeStatus.CLOSING,
            TradeStatus.PROTECTION_FAILED,
            TradeStatus.EMERGENCY_CLOSING,
        }
    ),
    "pending": frozenset({TradeStatus.PENDING, TradeStatus.OPENING}),
    "closed": frozenset(
        {
            TradeStatus.CLOSED,
            TradeStatus.EXPIRED,
            TradeStatus.CANCELLED,
            TradeStatus.FAILED,
            TradeStatus.DENIED,
            TradeStatus.ERROR,
        }
    ),
}


def _refusal(detail: str) -> dict[Language, str] | None:
    """The owner's sentence for a refusal the Closer explained in English.

    The Closer's ``detail`` is written for the log, and the envelope's own
    message for ``conflict`` is "this conflicts with the current state" -- true
    of every refusal and useful for none. These are the refusals a person can
    actually hit from a button, said in words that tell them what to do next.
    Anything unrecognised falls back to the generic sentence rather than
    leaking log text into a Persian screen.
    """
    text = detail.lower()
    if "already flat" in text or "position is flat" in text:
        return {
            Language.FA: "این پوزیشن دیگر باز نیست؛ چیزی برای بستن نمانده.",
            Language.EN: "This position is no longer open; there is nothing left to close.",
        }
    if "would fire immediately" in text:
        return {
            Language.FA: (
                "قیمت فعلی از این حد ضرر عبور کرده؛ اگر ثبت شود بلافاصله پوزیشن را می‌بندد. "
                "تا وقتی پوزیشن در سود نیست، حد ضرر را نمی‌شود به نقطه‌ی ورود برد."
            ),
            Language.EN: (
                "The price is already past this stop, so it would close the position at once. "
                "The stop can only go to the entry once the position is in profit."
            ),
        }
    if "nothing has filled" in text:
        return {
            Language.FA: "هنوز چیزی پر نشده، پس نقطه‌ی ورودی برای سربه‌سر وجود ندارد.",
            Language.EN: "Nothing has filled yet, so there is no entry to break even with.",
        }
    if "something has filled" in text:
        return {
            Language.FA: "بخشی از این سفارش پر شده؛ به‌جای لغو، پوزیشن را ببندید.",
            Language.EN: "Part of this order has filled; close the position instead of cancelling.",
        }
    if "would not cancel" in text:
        return {
            Language.FA: "صرافی لغو را نپذیرفت. چند ثانیه بعد دوباره امتحان کنید.",
            Language.EN: "The exchange did not accept the cancel. Try again in a few seconds.",
        }
    if "no started adapter" in text:
        return {
            Language.FA: "اتصال به صرافی برای این حساب برقرار نیست.",
            Language.EN: "This account is not connected to the exchange right now.",
        }
    if text.startswith("already "):
        return {
            Language.FA: "این سفارش دیگر فعال نیست.",
            Language.EN: "This order is no longer active.",
        }
    return None


async def _naming(uow: UnitOfWork) -> tuple[dict[int, str], dict[int, str]]:
    """Account labels and channel titles, read once for the whole page.

    A channel with no title falls back to its id rather than to ``None``: the
    card has to say *something* about where a signal came from, and "channel 7"
    is more use than a blank.
    """
    accounts = {int(a.id): a.label for a in await uow.accounts.list_enabled()}
    channels = {int(c.id): (c.title or f"#{int(c.id)}") for c in await uow.channels.list_enabled()}
    return accounts, channels


def _planned_entry(trade: Any) -> Decimal | None:
    """Where the entry was asked for, before anything filled.

    ``avg_entry_price`` is ``None`` until a fill, so a resting entry reached the
    card as no price at all and was drawn as ``0`` -- "entry 0, the price must
    rise 0.00% to fill". The plan the trade was sized against is in its own
    snapshot, and that is the number the order was sent with.
    """
    plan = (trade.risk_profile_snapshot or {}).get("plan") or {}
    raw = plan.get("weighted_entry")
    if raw is None:
        return None
    try:
        return Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None


def _summary(
    trade: Any, legs: list[Any], accounts: dict[int, str], channels: dict[int, str]
) -> TradeSummary:
    targets = [leg for leg in legs if leg.kind is LegKind.TP]
    return TradeSummary(
        trade_id=int(trade.id),
        account_id=int(trade.exchange_account_id),
        account_label=accounts.get(int(trade.exchange_account_id), "?"),
        channel_id=int(trade.channel_id) if trade.channel_id is not None else None,
        channel_title=channels.get(int(trade.channel_id)) if trade.channel_id else None,
        symbol=trade.symbol,
        side=trade.side,
        status=trade.status,
        mode=trade.mode,
        leverage=trade.leverage,
        entry_seq=int(getattr(trade, "entry_seq", 1) or 1),
        planned_qty=trade.planned_qty,
        filled_qty=trade.filled_qty,
        closed_qty=trade.closed_qty,
        avg_entry=trade.avg_entry_price,
        entry_price=(
            trade.avg_entry_price if trade.avg_entry_price is not None else _planned_entry(trade)
        ),
        sl_price=trade.sl_price,
        initial_sl_price=trade.initial_sl_price,
        sl_confirmed=bool(trade.sl_confirmed),
        realized_pnl=trade.realized_pnl,
        fees_paid=trade.fees_paid,
        planned_risk_usd=trade.planned_risk_usd,
        exit_reason=trade.exit_reason,
        targets_done=sum(1 for leg in targets if leg.status is LegStatus.FILLED),
        targets_total=len(targets),
        targets=tuple(
            TargetRung(
                price=leg.target_price,
                filled=leg.status is LegStatus.FILLED,
                share_pct=leg.share_pct,
            )
            for leg in targets
            if leg.target_price is not None
        ),
        opened_at=trade.opened_at,
        closed_at=trade.closed_at,
        expires_at=trade.expires_at,
        updated_at=trade.updated_at,
    )


@router.get("", response_model=Page[TradeSummary])
async def list_trades(
    _claims: ClaimsDep,
    uow: ReadDep,
    response: Response,
    bucket: str | None = Query(default=None),
    account_id: int | None = Query(default=None),
    symbol: str | None = Query(default=None),
    updated_since: dt.datetime | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = Query(default=None),
) -> Page[TradeSummary]:
    """The positions list.

    ``updated_since`` is what the WebSocket's reconnect uses to fill a gap: a
    dropped connection must not produce a stale screen, and it must not produce
    a full refetch either.
    """
    response.headers["Cache-Control"] = "no-store"

    if bucket is not None and bucket not in BUCKETS:
        raise ApiError(ErrorCode.VALIDATION_FAILED, field="bucket", allowed=sorted(BUCKETS))

    rows = await uow.trades.page(
        statuses=BUCKETS.get(bucket) if bucket else None,
        exchange_account_id=account_id,
        symbol=symbol,
        updated_since=updated_since,
        limit=limit + 1,
        cursor=int(cursor) if cursor and cursor.isdigit() else None,
    )
    more = len(rows) > limit
    rows = rows[:limit]

    accounts, channels = await _naming(uow)
    # One query for every leg on the page. Fetching them per trade here was an
    # N+1 sitting directly under a docstring that said it was not one.
    ladders = await uow.trades.legs_for([int(trade.id) for trade in rows])
    items = [_summary(trade, ladders.get(int(trade.id), []), accounts, channels) for trade in rows]

    return Page[TradeSummary](
        items=tuple(items),
        next_cursor=str(int(rows[-1].id)) if more and rows else None,
    )


@router.get("/{trade_id}", response_model=TradeDetail)
async def read_trade(
    trade_id: int, _claims: ClaimsDep, uow: ReadDep, response: Response
) -> TradeDetail:
    """One trade, with its ladder, its orders and its fills."""
    response.headers["Cache-Control"] = "no-store"

    trade = await uow.trades.get(trade_id)
    if trade is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="trade", id=trade_id)

    legs = list(await uow.trades.legs(trade_id))
    orders = list(await uow.orders.for_trade(trade_id))
    fills = list(await uow.fills.for_trade(trade_id))
    accounts, channels = await _naming(uow)

    base = _summary(trade, legs, accounts, channels)
    return TradeDetail(
        **base.model_dump(),
        bracket_mode=trade.bracket_mode,
        planned_notional_usd=trade.planned_notional_usd,
        funding_paid=trade.funding_paid,
        deny_reason=trade.deny_reason,
        deny_details=trade.deny_details,
        risk_profile_snapshot=trade.risk_profile_snapshot,
        correlation_id=trade.correlation_id,
        signal_id=trade.parsed_signal_id,
        legs=tuple(
            LegOut(
                leg_index=leg.leg_index,
                kind=leg.kind,
                status=leg.status,
                target_price=leg.target_price,
                share_pct=leg.share_pct,
                planned_qty=leg.planned_qty,
                filled_qty=leg.filled_qty,
                realized_pnl=leg.realized_pnl,
                hit_at=leg.hit_at,
            )
            for leg in legs
        ),
        orders=tuple(
            OrderOut(
                order_id=int(order.id),
                client_order_id=order.client_order_id,
                exchange_order_id=order.exchange_order_id,
                purpose=order.purpose,
                type=order.order_type,
                status=order.status,
                price=order.price,
                amount=order.amount,
                filled=order.filled,
                average=order.avg_fill_price,
                reduce_only=bool(order.reduce_only),
                created_at=order.created_at,
            )
            for order in orders
        ),
        fills=tuple(
            FillOut(
                fill_id=int(fill.id),
                price=fill.price,
                qty=fill.qty,
                fee=fill.fee if fill.fee is not None else ZERO,
                fee_asset=fill.fee_currency,
                filled_at=fill.traded_at,
            )
            for fill in fills
        ),
    )


@router.post("/{trade_id}/close", response_model=dict)
async def close_trade(
    trade_id: int,
    body: CloseRequest,
    _claims: ClaimsDep,
    closer: CloserDep,
    response: Response,
) -> dict[str, Any]:
    """Close a percentage of what remains, at market.

    Of *what remains*, not of the original -- "close half" said twice closes
    half and then half of the half, which is what the words mean and what a
    second tap should do. That rule lives in the Closer and is not restated here.
    """
    response.headers["Cache-Control"] = "no-store"
    result = await closer.close(trade_id, percent=body.percent)
    if not result.accepted:
        # The venue or the position's own state said no, and the sentence it
        # gave is the useful part. A generic 500 would throw it away.
        raise ApiError(
            ErrorCode.CONFLICT,
            trade_id=trade_id,
            reason=result.detail,
            messages=_refusal(result.detail),
        )

    log.info("api.close", trade_id=trade_id, percent=str(body.percent))
    # The chat hears about it too. The bot's own close button replies in place;
    # a close from the Mini App said nothing in Telegram at all.
    await closer.announce(result, reason=ExitReason.MANUAL)
    return {
        "trade_id": result.trade_id,
        "requested_qty": str(result.requested_qty),
        "client_order_id": result.client_order_id,
        "detail": result.detail,
    }


@router.post("/{trade_id}/stop", response_model=dict)
async def move_stop(
    trade_id: int,
    body: StopRequest,
    _claims: ClaimsDep,
    uow: ReadDep,
    closer: CloserDep,
    response: Response,
) -> dict[str, Any]:
    """Move the stop, or take it to break-even.

    ``break_even`` is resolved here rather than by the client because the server
    knows the average entry. A client computing it would be computing from a
    number it was told about earlier, which is exactly the moment a partial fill
    changes it.
    """
    response.headers["Cache-Control"] = "no-store"

    price = body.price
    if body.break_even:
        trade = await uow.trades.get(trade_id)
        if trade is None:
            raise ApiError(ErrorCode.NOT_FOUND, resource="trade", id=trade_id)
        if trade.avg_entry_price is None:
            reason = "nothing has filled yet, so there is no entry to be even with"
            raise ApiError(
                ErrorCode.CONFLICT,
                trade_id=trade_id,
                reason=reason,
                messages=_refusal(reason),
            )
        price = trade.avg_entry_price

    if price is None:
        raise ApiError(
            ErrorCode.VALIDATION_FAILED, field="price", reason="send a price or break_even"
        )

    change = await closer.move_stop(trade_id, price)
    if not change.applied:
        raise ApiError(
            ErrorCode.CONFLICT,
            trade_id=trade_id,
            reason=change.detail,
            messages=_refusal(change.detail),
        )

    log.info("api.move_stop", trade_id=trade_id, new_stop=str(price))
    await closer.announce_stop(change, break_even=bool(body.break_even))
    return {
        "trade_id": change.trade_id,
        "previous": str(change.previous) if change.previous is not None else None,
        "new_stop": str(change.new_stop) if change.new_stop is not None else None,
    }


@router.post("/{trade_id}/cancel", response_model=dict)
async def cancel_trade(
    trade_id: int,
    _claims: ClaimsDep,
    uow: ReadDep,
    closer: CloserDep,
    response: Response,
) -> dict[str, Any]:
    """Abandon an entry that has not filled.

    Distinct from ``/close`` on purpose. Cancelling a resting entry and closing
    a live position are different acts with different risks, and one button that
    did whichever the status implied would be a button whose meaning changes
    while you are looking at it.
    """
    response.headers["Cache-Control"] = "no-store"

    trade = await uow.trades.get(trade_id)
    if trade is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="trade", id=trade_id)
    if trade.status not in ACTIVE_TRADE_STATUSES:
        reason = f"already {trade.status.value}"
        raise ApiError(
            ErrorCode.CONFLICT, trade_id=trade_id, reason=reason, messages=_refusal(reason)
        )
    if trade.filled_qty > ZERO:
        reason = "something has filled -- close it instead of cancelling it"
        raise ApiError(
            ErrorCode.CONFLICT, trade_id=trade_id, reason=reason, messages=_refusal(reason)
        )

    cancelled = await closer.cancel(trade_id)
    if not cancelled:
        reason = "the venue would not cancel it"
        raise ApiError(
            ErrorCode.CONFLICT, trade_id=trade_id, reason=reason, messages=_refusal(reason)
        )

    log.info("api.cancel", trade_id=trade_id)
    return {"trade_id": trade_id, "cancelled": True}
