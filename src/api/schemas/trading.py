"""``/trades`` -- what was opened, what it is doing, and what happened to it.

**Two shapes, and the split is the point.** :class:`TradeSummary` is what a card
in a list needs and nothing more; :class:`TradeDetail` adds the ladder, the
orders and the fills. The positions tab renders fifty summaries and one detail,
so putting the timeline in the summary would mean fetching fifty timelines to
draw fifty cards.

**No unrealized P&L on either.** It needs a mark price, a mark price is a call
to the venue, and a list endpoint that fans out to BingX is a list endpoint that
times out when BingX is slow. The WebSocket carries live prices; a REST list
carries what the database agreed with the venue.

**The stop is three fields, not one.** ``sl_price`` is where it sits,
``initial_sl_price`` is where it started, and ``sl_confirmed`` is whether the
venue is actually holding it. Only the third answers the question that matters,
and it is the one a naive schema would omit.
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from src.api.schemas.base import Amount, ApiRequest, ApiResponse, PageParams, Timestamp
from src.domain.enums import (
    BracketMode,
    ExitReason,
    LegKind,
    LegStatus,
    OrderPurpose,
    OrderStatus,
    OrderType,
    Side,
    TradeMode,
    TradeStatus,
)


class LegOut(ApiResponse):
    """One rung of the ladder, or the stop.

    ``share_pct`` is what the owner set; ``planned_qty`` is what that became
    after the venue's step size was applied. Showing both is how a "why is TP2
    smaller than TP1" question answers itself.
    """

    leg_index: int
    kind: LegKind
    status: LegStatus
    target_price: Amount | None = None
    share_pct: Amount | None = None
    planned_qty: Amount
    filled_qty: Amount
    realized_pnl: Amount | None = None
    hit_at: Timestamp | None = None


class OrderOut(ApiResponse):
    """One order as the venue knows it.

    ``client_order_id`` is ours and is what makes a reconciliation possible at
    all: it is how an order the venue accepted but we failed to write down is
    found again after a crash.

    **``purpose`` and ``type`` are different questions and both are here.**
    ``type`` is the mechanism -- market, limit, stop-market -- and ``purpose``
    is what the order was *for*. They come apart exactly where it matters: an
    entry and an emergency close are both ``market``, and a timeline built on
    ``type`` alone would narrate them with the same sentence.
    """

    order_id: int
    client_order_id: str | None = None
    exchange_order_id: str | None = None
    purpose: OrderPurpose
    type: OrderType
    status: OrderStatus
    price: Amount | None = None
    amount: Amount | None = None
    filled: Amount
    average: Amount | None = None
    reduce_only: bool = False
    created_at: Timestamp


class FillOut(ApiResponse):
    """One execution. Fees carried separately because they are not P&L."""

    fill_id: int
    price: Amount
    qty: Amount
    fee: Amount
    fee_asset: str | None = None
    filled_at: Timestamp


class TargetRung(ApiResponse):
    """One take-profit, as a card needs it: a price and whether it paid.

    ``filled`` is a *record* that the market traded there -- it is the only
    reason the order could have filled -- which is why the price track can draw
    how far a position actually got even when it has since retraced.
    """

    price: Amount
    filled: bool = False
    #: What share of the position this rung takes, as the owner set it. The
    #: card used to draw an even split for want of it -- "33.333%" on each of
    #: three targets planned at 50/30/20.
    share_pct: Amount | None = None


class TradeSummary(ApiResponse):
    """A card in the positions list."""

    trade_id: int
    account_id: int
    account_label: str
    channel_id: int | None = None
    channel_title: str | None = None

    symbol: str
    side: Side
    status: TradeStatus
    mode: TradeMode
    leverage: int
    #: Which entry rung of its signal this card is. 1 for every whole-signal
    #: trade; 2+ marks the independent trades a tiered signal is split into.
    entry_seq: int = 1

    planned_qty: Amount | None = None
    filled_qty: Amount
    closed_qty: Amount
    avg_entry: Amount | None = None
    #: The average fill once there is one, and the planned entry until then.
    #: ``avg_entry`` alone is ``None`` for a resting order, which the pending
    #: card drew as an entry at zero.
    entry_price: Amount | None = None

    #: Where the stop sits now.
    sl_price: Amount | None = None
    #: Where it started. Different from ``sl_price`` means it has been trailed.
    initial_sl_price: Amount | None = None
    #: The venue has acknowledged it. ``false`` on an open position is the one
    #: state this whole system exists to prevent.
    sl_confirmed: bool = False

    realized_pnl: Amount
    fees_paid: Amount
    #: What this trade was sized to risk, recorded at sizing time. The closed
    #: card divides by it to show R -- forty dollars on a trade that risked
    #: twenty and forty on one that risked two hundred are not the same event,
    #: and dollars say they are.
    planned_risk_usd: Amount | None = None
    exit_reason: ExitReason | None = None

    targets_done: int = 0
    targets_total: int = 0
    #: The ladder itself, because the card draws it rather than counting it. A
    #: summary that carried only "1 of 3" would make the price track on every
    #: card a second request.
    targets: tuple[TargetRung, ...] = ()

    opened_at: Timestamp | None = None
    closed_at: Timestamp | None = None
    expires_at: Timestamp | None = None
    updated_at: Timestamp


class TradeDetail(TradeSummary):
    """The card, plus everything behind it."""

    bracket_mode: BracketMode
    planned_notional_usd: Amount | None = None
    funding_paid: Amount
    deny_reason: str | None = None
    deny_details: dict | None = None
    #: The profile as it was *when this traded*, not as it is now. A trade sized
    #: under one set of rules must keep explaining itself under those rules;
    #: reading the live profile would rewrite history every time it is edited.
    risk_profile_snapshot: dict | None = None
    correlation_id: str | None = None
    #: The parsed signal this trade came from, when it came from one. Carried so
    #: the detail sheet can fetch the original message on demand rather than
    #: every trade dragging its channel text through every list response.
    #: ``None`` for a trade opened by hand or adopted by reconciliation.
    signal_id: int | None = None

    legs: tuple[LegOut, ...] = ()
    orders: tuple[OrderOut, ...] = ()
    fills: tuple[FillOut, ...] = ()


class TradeQuery(PageParams):
    """Filters for the positions list.

    ``status`` takes the segmented control's three buckets rather than the
    fourteen raw statuses -- the client should not have to know which of
    ``opening``, ``pending`` and ``protection_failed`` count as open.
    """

    #: ``open`` | ``pending`` | ``closed``. Omitted means everything.
    bucket: str | None = None
    account_id: int | None = None
    symbol: str | None = None
    #: For the WebSocket's gap-filling: anything that changed since this instant.
    updated_since: Timestamp | None = None


class CloseRequest(ApiRequest):
    """Close some or all of a position, at market.

    A percentage rather than a quantity, because the button says "close half"
    and a client computing the quantity is a client that can compute it from a
    stale filled size and try to close more than is open.

    The bound lives here rather than in the handler so that it appears in the
    OpenAPI document and is enforced by one declaration instead of a branch.

    It does **not** change which refusal a caller sees first. FastAPI resolves a
    handler's dependencies before validating its body, so on a box with no
    started adapter the "nothing to send this to" 503 arrives ahead of any 422
    about the number. That ordering is acceptable rather than accidental: with
    no venue, no percentage is closeable, and the 503 is the more useful of the
    two answers. Worth knowing when reading a 503 that seems to ignore an
    obviously invalid body.
    """

    percent: Annotated[Amount, Field(gt=0, le=100)]


class StopRequest(ApiRequest):
    """Move the stop.

    ``break_even`` is its own flag rather than a price the client computes: the
    server knows the average entry and the fee model, and a break-even that does
    not cover fees is not break-even.
    """

    price: Amount | None = None
    break_even: bool = False


__all__ = [
    "CloseRequest",
    "FillOut",
    "LegOut",
    "OrderOut",
    "StopRequest",
    "TargetRung",
    "TradeDetail",
    "TradeQuery",
    "TradeSummary",
]
