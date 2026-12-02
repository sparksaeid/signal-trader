"""BingX USDT-M perpetuals.

Short, because it should be: everything general lives in
:class:`~src.exchanges.ccxt_base.CcxtAdapter`, and what remains here is the list
of things BingX genuinely does differently. Each one was found by reading the
installed ccxt's own source rather than the venue's documentation, because the
library is what actually makes the call.

* ``setLeverage`` requires a ``side`` -- ``BOTH`` in one-way mode, and both
  ``LONG`` and ``SHORT`` in hedge mode, which is two calls. ccxt raises
  ``ArgumentsRequired`` without it, which reads like a ccxt bug and is not.
* Stops watch a *working type*. ``MARK_PRICE`` is the default and the right one:
  a stop against the last-traded price is picked off by a wick that the mark
  never sees.
* Equity is in the raw payload, not in ccxt's unified balance. Position sizing
  needs balance **plus unrealised P&L**, because an open loser reduces what is
  actually risk-able -- and without this the bot would keep betting the same
  stake out of a shrinking account.
* ``fetchMyTrades`` requires a symbol. The port allows ``None``; BingX does not,
  so it says so plainly instead of failing with an argument error three layers
  down.

Demo trading needs no code here at all: the same API keys against
``open-api-vst.bingx.com``, reached by ``set_sandbox_mode(True)`` in the base
class, funded with virtual VST. That is what makes the whole of phase 2 testable
without real money -- and why the balance code never assumes USDT.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar

from src.domain.enums import OrderSide, PositionMode, Side
from src.domain.money import ZERO
from src.exchanges.ccxt_base import AdapterConfig, CcxtAdapter, to_datetime, to_decimal
from src.exchanges.errors import NotSupportedError
from src.exchanges.models import Balance, FillSnapshot
from src.exchanges.port import TriggerBy
from src.exchanges.resilience import RateLimits

#: Deliberately well below BingX's published caps. This system places a handful
#: of orders a minute at peak, so there is nothing to gain from running near a
#: limit and a rate-limited order during a fill is expensive.
BINGX_LIMITS = RateLimits(public_per_second=8.0, read_per_second=5.0, order_per_second=3.0)

#: BingX's names for which price a trigger watches.
_WORKING_TYPE: dict[TriggerBy, str] = {
    TriggerBy.MARK: "MARK_PRICE",
    TriggerBy.LAST: "CONTRACT_PRICE",
    TriggerBy.INDEX: "INDEX_PRICE",
}


#: How BingX says an order is not there.
#:
#: **The sentence, not the code.** This used to include ``109400`` on the
#: reasoning that the code was "the reliable half". It is not reliable: BingX
#: reuses 109400 for at least one entirely different refusal, and it is one this
#: system meets --
#:
#:     109400  In the Hedge mode, the 'PositionSide' field can only be set to
#:             LONG or SHORT
#:
#: which arrived on every entry order for a week on the client's box. Matching
#: the bare code meant any cancel that hit a hedge-mode rejection would have been
#: swallowed as "already gone", and the reconciler would have recorded a
#: protective order as tidied away while it was still live on the venue. A stop
#: believed cancelled and actually resting is the failure this codebase spends
#: the most effort avoiding, reached through a string match.
_MISSING_ORDER_MARKERS = ("order not exist", "order does not exist", "order not found")


class BingXAdapter(CcxtAdapter):
    venue: ClassVar[str] = "bingx"

    def __init__(self, config: AdapterConfig, **kwargs: Any) -> None:
        if config.exchange_id != self.venue:
            raise ValueError(f"BingXAdapter built with exchange_id={config.exchange_id!r}")
        super().__init__(config, **kwargs)

    # -- venue quirks ------------------------------------------------------

    def _is_missing_order(self, exc: BaseException) -> bool:
        """BingX answers a cancel for an order that is already gone with 109400.

        ccxt does not map that code to ``OrderNotFound``; it raises its generic
        ``ExchangeError`` with the venue's payload in the message. Found by
        running the phase-5 verification against the demo account, where the
        reconciler tried to tidy up an order the venue had already filled and
        the tolerated case was not tolerated.

        Matched on the payload because that is what is available -- ccxt does
        not surface the venue's error code as a field. Matched on the *sentence*
        rather than the code, because BingX reuses 109400: see the note on
        :data:`_MISSING_ORDER_MARKERS`.
        """
        if super()._is_missing_order(exc):
            return True
        message = str(exc).lower()
        return any(marker in message for marker in _MISSING_ORDER_MARKERS)

    def _leverage_param_sets(self) -> tuple[dict[str, Any], ...]:
        """BingX asks which side the leverage is for, and hedge mode has two.

        ccxt raises ``ArgumentsRequired`` without a ``side``, which reads like a
        ccxt bug and is not. In one-way mode the account holds a single ``BOTH``
        position; in hedge mode long and short are separate positions with
        separate leverage, and setting one and not the other is a half-applied
        setting that only becomes visible on the trade that loses.
        """
        if self.position_mode is PositionMode.HEDGE:
            return ({"side": "LONG"}, {"side": "SHORT"})
        return ({"side": "BOTH"},)

    def _trigger_params(self, trigger_by: TriggerBy) -> dict[str, Any]:
        return {"workingType": _WORKING_TYPE[trigger_by]}

    def _to_balance(self, raw: Mapping[str, Any]) -> Balance:
        """Free, used and total as BingX means them, not as ccxt flattens them.

        ccxt's unified balance for BingX swap puts ``availableMargin`` in both
        ``free`` and ``total`` and reports ``used`` as zero, dropping
        ``frozenMargin`` -- the margin a resting order has reserved. So the
        moment an entry order was placed, the account's "total" fell by that
        reservation: 99,262 VST became 91,469 on the dashboard with no position
        open and nothing lost. Read on the demo account on 2026-09-13.

        ``balance`` is the wallet; what is reserved by orders and held by
        positions is ``frozenMargin + usedMargin``; ``availableMargin`` is what a
        new order may use. The generic mapping stays the fallback for a payload
        that does not carry these fields.
        """
        generic = super()._to_balance(raw)
        entries = ((raw.get("info") or {}).get("data")) or []
        if isinstance(entries, Mapping):
            entries = [entries]
        for entry in entries:
            if not isinstance(entry, Mapping) or entry.get("asset") != generic.settle_asset:
                continue
            wallet = to_decimal(entry.get("balance"))
            available = to_decimal(entry.get("availableMargin"))
            if wallet is None or available is None:
                break
            used = (to_decimal(entry.get("usedMargin")) or ZERO) + (
                to_decimal(entry.get("frozenMargin")) or ZERO
            )
            return Balance(
                settle_asset=generic.settle_asset,
                free=available,
                used=used,
                total=wallet,
                equity=to_decimal(entry.get("equity")),
                raw=generic.raw,
            )
        return generic

    def _equity_from(self, raw: Mapping[str, Any], asset: str) -> Decimal | None:
        """Balance plus unrealised P&L, straight from BingX's own payload.

        ccxt's unified balance carries free/used/total but not equity, and the
        difference is exactly the open positions' unrealised P&L -- which is the
        number risk sizing has to use.
        """
        entries = ((raw.get("info") or {}).get("data")) or []
        if isinstance(entries, Mapping):
            entries = [entries]
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            if entry.get("asset") == asset:
                return to_decimal(entry.get("equity"))
        return None

    async def fetch_my_trades(
        self, symbol: str | None = None, since: datetime | None = None
    ) -> Sequence[FillSnapshot]:
        if symbol is None:
            raise NotSupportedError(
                "BingX cannot list trades across all symbols; ask per symbol",
                venue=self.code,
            )
        return await super().fetch_my_trades(symbol, since)

    def _my_trades_params(self) -> dict[str, Any]:
        """Quantities in coins, not contracts.

        ccxt asks BingX for ``tradingUnit=CONT`` unless told otherwise, and the
        venue then reports ``volume`` in contract steps: 670567 for a 67056.7 UB
        position. ccxt's own ``amount`` for the same fill was 1,059,495.86,
        which is neither.
        """
        return {"tradingUnit": "COIN"}

    def _to_fill(self, raw: Mapping[str, Any]) -> FillSnapshot | None:
        """One execution from ``/trade/allFillOrders``, read from the payload.

        ccxt's parsed trade is unusable here, and that is why a position the
        venue closed was recorded as closed for nothing: it has no ``id`` (the
        endpoint returns no trade id), so the generic mapping dropped every
        fill; and its ``amount`` is not the quantity. Trades 26 and 51 were
        stopped out on 2026-09-15 for about -499 and -481 VST and were booked
        at 0.00, because the one read that could have priced them returned
        nothing.

        The payload carries what is needed: ``orderId``, ``volume`` (in coins,
        see :meth:`_my_trades_params`), ``price``, ``commission`` (negative when
        paid), ``filledTm`` and ``positionSide``. With no trade id, the
        execution is identified by order, time and size -- enough to tell two
        pieces of one order apart, which is what deduplication needs.
        """
        info = raw.get("info") or {}
        if not isinstance(info, Mapping):
            return super()._to_fill(raw)
        order_id = info.get("orderId") or raw.get("order")
        amount = to_decimal(info.get("volume"))
        price = to_decimal(info.get("price") or info.get("tradePrice")) or to_decimal(
            raw.get("price")
        )
        if not order_id or amount is None or amount <= ZERO or price is None:
            return super()._to_fill(raw)
        commission = to_decimal(info.get("commission"))
        stamp = raw.get("timestamp")
        trade_id = info.get("tradeId") or f"{order_id}:{info.get('filledTm') or stamp}:{amount}"
        side = str(info.get("side") or raw.get("side") or "").lower()
        position_side = str(info.get("positionSide") or "").upper()
        return FillSnapshot(
            exchange_trade_id=str(trade_id),
            exchange_order_id=str(order_id),
            client_order_id=info.get("clientOrderId") or raw.get("clientOrderId") or None,
            symbol=str(raw.get("symbol") or ""),
            side=OrderSide.SELL if side == "sell" else OrderSide.BUY,
            price=price,
            amount=amount,
            fee=abs(commission) if commission is not None else None,
            fee_currency=info.get("currency") or (raw.get("fee") or {}).get("currency"),
            is_maker=None,
            realized_pnl=to_decimal(info.get("realizedPnl") or info.get("realisedPNL")),
            timestamp=to_datetime(stamp),
            position_side=(
                Side.LONG
                if position_side == "LONG"
                else Side.SHORT
                if position_side == "SHORT"
                else None
            ),
            venue_order_type=str(info.get("type") or info.get("orderType") or "") or None,
        )
