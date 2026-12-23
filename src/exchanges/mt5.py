"""MetaTrader 5 through the Signal Trader bridge.

The adapter speaks the same :class:`~src.exchanges.port.ExchangeAdapter` contract
as BingX. The difference is the transport: a command is written to
``mt5_command``, the bridge polls it, executes locally and posts a result. The
adapter waits for that result with a bounded timeout and turns a timeout into
:class:`AmbiguousResultError` -- never into a retry.

No MT5 password exists in this process. The only credential is the link token,
stored as a hash in the database and presented by the bridge on every call.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import re
import time
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from typing import Any

from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.base import utcnow
from src.db.models.account import ExchangeAccount
from src.db.models.mt5 import Mt5Command, Mt5Link
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    InstrumentKind,
    MarginMode,
    Mt5CommandKind,
    Mt5CommandStatus,
    OrderPurpose,
    OrderSide,
    OrderStatus,
    OrderType,
    PositionMode,
    Side,
)
from src.domain.money import ZERO
from src.exchanges.capabilities import MT5, Capabilities
from src.exchanges.errors import (
    AmbiguousResultError,
    ExchangeUnavailableError,
    InvalidOrderError,
    NoMarketPriceError,
    NotSupportedError,
    OrderNotFoundError,
    PositionGoneError,
    SymbolNotSupportedError,
)
from src.exchanges.models import (
    Balance,
    FillSnapshot,
    HealthReport,
    OrderSnapshot,
    PositionSnapshot,
    RoundDir,
    SymbolSpec,
)
from src.exchanges.port import (
    AmendStopRequest,
    BracketAck,
    BracketRequest,
    EntryRequest,
    OrderAck,
)

log = get_logger(__name__)

_SYMBOL_CLEAN = re.compile(r"[^A-Z0-9]")


def _balance_from_snapshot(snap: Mapping[str, Any], currency: str) -> Balance:
    """The account's balance, with the terminal's zero-equity glitch handled.

    MT5 can report ``balance=10.66`` with ``equity=0`` and ``margin_free=0`` for
    a funded account with no positions -- seen on the real Aron account on
    2026-12-14, where trades 146 and 147 were denied ``no_balance``. The balance
    is the settled cash, so when there are no positions and equity/free are
    zero, use it. Refusing a funded account because the terminal has not
    populated equity is how a live account appears to have no money.
    """

    def dec(key: str) -> Decimal:
        try:
            value = Decimal(str(snap.get(key, "0")))
        except Exception:
            return ZERO
        return value if value.is_finite() else ZERO

    total = dec("balance")
    equity = dec("equity")
    free = dec("margin_free")
    used = dec("margin_used")
    positions = snap.get("positions") or ()
    if total > ZERO and equity <= ZERO and not positions:
        equity = total
    if total > ZERO and free <= ZERO and used <= ZERO:
        free = total
    return Balance(
        settle_asset=str(snap.get("currency") or currency),
        free=free,
        used=used,
        total=total,
        equity=equity,
    )


class Mt5Adapter:
    """One bridge link, presented as an exchange adapter."""

    code = "mt5"

    def __init__(
        self,
        *,
        settings: Settings,
        uow_factory: UnitOfWorkFactory,
        account: ExchangeAccount,
        link: Mt5Link,
    ) -> None:
        self._settings = settings
        self._uow = uow_factory
        self._account = account
        self.account_id = int(account.id)
        self._link_id = int(link.id)
        self._owner_id = uow_factory.owner_id
        if self._owner_id is None:  # pragma: no cover - composition guarantees it
            raise ValueError("the MT5 adapter needs a tenant-bound unit of work")
        self.capabilities: Capabilities = MT5
        self._specs: dict[str, SymbolSpec] = {}
        self._started = False

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        async with self._uow.read_only() as uow:
            link = await uow.mt5_links.get(self._link_id)
            if link is None:
                raise ExchangeUnavailableError("the bridge link no longer exists")
            if link.status.value == "revoked":
                raise ExchangeUnavailableError("the bridge link is revoked")
        await self.load_markets()
        self._started = True

    async def close(self) -> None:
        self._started = False

    async def health_check(self) -> HealthReport:
        async with self._uow.read_only() as uow:
            link = await uow.mt5_links.get(self._link_id)
            if link is None:
                return HealthReport(ok=False, detail="bridge link missing")
            return HealthReport(
                ok=link.status.value == "connected",
                detail=link.last_error or link.status.value,
                settle_asset=link.currency,
            )

    # ------------------------------------------------------------------ markets

    def _load_specs(self, link: Mt5Link) -> None:
        self._specs.clear()
        for raw in link.symbols_snapshot or ():
            if not isinstance(raw, dict):
                continue
            name = _clean_symbol(str(raw.get("symbol") or raw.get("name") or ""))
            if not name:
                continue
            spec = _spec_from_ea(raw, name, link.currency or "USD")
            self._specs[name] = spec
            self._specs[name.upper()] = spec

    async def load_markets(self, *, reload: bool = False) -> None:
        async with self._uow.read_only() as uow:
            link = await uow.mt5_links.get(self._link_id)
            symbols = list(link.symbols_snapshot) if link and link.symbols_snapshot else []
        if not symbols:
            # Nothing has populated symbols_snapshot yet; ask the terminal
            # once and persist the answer. Without specs a signal cannot be
            # sized, so this is the difference between connected and usable.
            status, result = await self._command("sync_symbols", {}, wait_seconds=180)
            if status != "ok":
                raise ExchangeUnavailableError(f"MT5 symbol sync failed: {result}")
            symbols = list(result.get("symbols") or [])
            if not symbols:
                # An empty answer is a terminal that is not ready, not a broker
                # with no instruments. Persisting it marked the adapter started
                # with no specs, and every signal then denied `unknown_symbol`.
                raise ExchangeUnavailableError(
                    "MT5 returned no symbols; the terminal is not ready for sizing"
                )
            async with self._uow() as uow:
                link = await uow.mt5_links.get_for_update(self._link_id)
                if link is not None:
                    link.symbols_snapshot = symbols
        async with self._uow.read_only() as uow:
            link = await uow.mt5_links.get(self._link_id)
            if link is not None:
                self._load_specs(link)

    def spec(self, symbol: str) -> SymbolSpec:
        return self._specs[_resolve_symbol(self._specs, symbol)]

    def round_price(self, symbol: str, price: Decimal, *, direction: RoundDir) -> Decimal:
        return self.spec(symbol).round_price(price, direction)

    def round_amount(self, symbol: str, amount: Decimal, *, direction: RoundDir) -> Decimal:
        return self.spec(symbol).round_amount(amount, direction)

    def validate_order(self, symbol: str, price: Decimal, amount: Decimal) -> None:
        self.spec(symbol).validate(price, amount)

    async def mark_price(self, symbol: str) -> Decimal:
        return await self._price(symbol)

    async def last_price(self, symbol: str) -> Decimal:
        return await self._price(symbol)

    async def _price(self, symbol: str) -> Decimal:
        status, result = await self._command(
            "ping",
            {"symbols": [_broker_symbol(self._specs, symbol)]},
            wait_seconds=max(self._settings.mt5_command_timeout_seconds, 10),
        )
        if status != "ok":
            raise ExchangeUnavailableError(f"MT5 price request failed: {result.get('message')}")
        value = result.get("price") or result.get("ask") or result.get("bid")
        if value is None:
            reason = result.get("message")
            raise NoMarketPriceError(
                f"the broker returned no live price for {symbol}",
                reason=str(reason) if reason else "no_quote",
            )
        price = Decimal(str(value))
        if price <= 0:
            # A just-selected symbol answers (0, 0, 0) before its feed starts.
            # Treating that as a price denied a gold signal as "no entry price"
            # on 2026-12-07. Zero is not a quote.
            raise NoMarketPriceError(
                f"the broker returned no positive price for {symbol} (got {value})"
            )
        raw_tick_value = result.get("tick_value")
        if raw_tick_value not in (None, ""):
            try:
                tick_value = Decimal(str(raw_tick_value))
            except Exception:
                tick_value = ZERO
            if tick_value > ZERO:
                # The terminal computes trade_tick_value after the symbol gets
                # its first quote. The snapshot was synced before that, so an
                # active non-USD quote (GBPNZD) still had 0 there; the ping
                # brings the real value and the next spec() call uses it.
                self._apply_tick_value(symbol, tick_value)
        return price

    def _apply_tick_value(self, symbol: str, tick_value: Decimal) -> None:
        try:
            key = _resolve_symbol(self._specs, symbol)
        except SymbolNotSupportedError:
            return
        spec = self._specs[key]
        if spec.tick_value is not None and spec.tick_value > ZERO:
            return
        updated = replace(spec, tick_value=tick_value)
        self._specs[key] = updated
        self._specs[spec.symbol] = updated
        self._specs[spec.symbol.upper()] = updated

    # ------------------------------------------------------------------ account

    async def fetch_balance(self) -> Balance:
        async with self._uow.read_only() as uow:
            link = await uow.mt5_links.get(self._link_id)
            snapshot = dict(link.account_snapshot) if link and link.account_snapshot else None
            currency = str(link.currency or "USD") if link is not None else "USD"
        if snapshot is None:
            raise ExchangeUnavailableError("the bridge has not reported an account snapshot")
        snap = snapshot
        currency = str(snap.get("currency") or currency)
        return _balance_from_snapshot(snap, currency)

    async def fetch_positions(
        self, symbols: Sequence[str] | None = None, *, fresh: bool = False
    ) -> Sequence[PositionSnapshot]:
        if fresh:
            status, result = await self._command(
                "sync_account",
                {},
                wait_seconds=max(self._settings.mt5_command_timeout_seconds, 10),
            )
            if status != "ok":
                raise ExchangeUnavailableError(f"MT5 account sync failed: {result}")
            positions = list(result.get("positions") or ())
        else:
            async with self._uow.read_only() as uow:
                link = await uow.mt5_links.get(self._link_id)
                positions = (
                    list(link.account_snapshot.get("positions", []))
                    if link is not None and link.account_snapshot
                    else []
                )
        wanted: set[str] = set()
        for symbol in symbols or ():
            try:
                wanted.add(_resolve_symbol(self._specs, symbol))
            except SymbolNotSupportedError:
                continue
        # MT5 leverage is account-wide. An adopted position must carry it, or
        # the row says 1x and every margin/exposure number built from it is
        # wrong.
        leverage: int | None = None
        async with self._uow.read_only() as uow:
            link = await uow.mt5_links.get(self._link_id)
            if link is not None and link.account_snapshot:
                raw_leverage = link.account_snapshot.get("leverage")
                leverage = int(raw_leverage) if raw_leverage else None
        out: list[PositionSnapshot] = []
        for raw in positions:
            symbol = str(raw.get("symbol") or "")
            if symbols and _clean_symbol(symbol) not in wanted:
                continue
            side = Side.LONG if str(raw.get("type", "")).upper() == "BUY" else Side.SHORT
            ticket = raw.get("ticket")
            out.append(
                PositionSnapshot(
                    symbol=_clean_symbol(symbol),
                    side=side,
                    contracts=Decimal(str(raw.get("volume", "0"))),
                    entry_price=_dec_or_none(raw.get("price_open")),
                    ticket=str(ticket) if ticket is not None else None,
                    stop_loss=_dec_or_none(raw.get("sl")) or None,
                    take_profit=_dec_or_none(raw.get("tp")) or None,
                    mark_price=_dec_or_none(raw.get("price_current")),
                    unrealized_pnl=_dec_or_none(raw.get("profit")),
                    leverage=leverage,
                )
            )
        return out

    async def set_leverage(self, symbol: str, leverage: int) -> None:
        # The broker owns leverage for a retail terminal; the bridge reports it.
        return None

    async def set_margin_mode(self, symbol: str, mode: MarginMode) -> None:
        return None

    async def set_position_mode(self, *, hedge: bool) -> None:
        return None

    async def fetch_position_mode(self) -> PositionMode:
        return PositionMode.HEDGE

    # ------------------------------------------------------------------ writes

    async def place_entry(self, request: EntryRequest) -> OrderAck:
        payload = {
            "symbol": _broker_symbol(self._specs, request.symbol),
            "side": request.side.value.upper(),
            "volume": str(request.amount),
            "order_type": _order_type(request.order_type),
            "price": str(request.price) if request.price is not None else None,
            "trigger_price": (
                str(request.trigger_price) if request.trigger_price is not None else None
            ),
            "sl": str(request.stop_loss.trigger_price) if request.stop_loss else None,
            "tp": str(request.take_profit.trigger_price) if request.take_profit else None,
            "deviation": 20,
            "magic": _magic(request.client_order_id),
            "comment": request.client_order_id[:31],
            "client_order_id": request.client_order_id,
        }
        status, result = await self._command("open", payload)
        if status != "ok":
            raise InvalidOrderError(
                f"MT5 rejected the order: {result.get('message') or result.get('retcode')}",
                venue="mt5",
                retcode=result.get("retcode"),
            )
        # A LIMIT/STOP request is a pending order, not a fill. The worker
        # returns the pending ticket and a volume, which the first version read
        # as filled -- the trade then waited for a position the venue had not
        # created and the reconciler closed it.
        pending = request.order_type is not OrderType.MARKET
        filled = (
            Decimal("0")
            if pending
            else (_dec_or_none(result.get("filled_volume")) or request.amount)
        )
        return OrderAck(
            client_order_id=request.client_order_id,
            exchange_order_id=str(result.get("ticket")) if result.get("ticket") else None,
            symbol=request.symbol,
            status=(
                OrderStatus.OPEN
                if pending
                else OrderStatus.FILLED
                if filled >= request.amount
                else OrderStatus.OPEN
            ),
            purpose=OrderPurpose.ENTRY,
            filled=filled,
            average=None if pending else (_dec_or_none(result.get("price")) or request.price),
            stop_attached=request.stop_loss is not None,
            submitted_at=utcnow(),
            raw=result,
        )

    async def place_bracket(self, request: BracketRequest) -> BracketAck:
        """MT5 holds one take-profit on the position; the ladder is bot-managed.

        The executor attaches the **last** rung to the entry, and
        :class:`~src.trading.targets.TargetManager` closes the earlier rungs at
        the market as their prices are reached. There is no separate trigger
        order to place here; returning an empty acknowledgement is the honest
        answer if a caller reaches it anyway.
        """
        return BracketAck()

    async def amend_stop(self, request: AmendStopRequest) -> OrderAck:
        # The stop is a property of the position, and ``TRADE_ACTION_SLTP``
        # takes the stop and the take-profit in one request. Sending an empty
        # TP here would take the attached target off the position, so the
        # current target travels with the new stop.
        positions = await self.fetch_positions([request.replacement.symbol], fresh=True)
        wanted = Side.LONG if request.replacement.side is OrderSide.BUY else Side.SHORT
        current = next(
            (position for position in positions if position.side is wanted),
            None,
        )
        ticket = request.previous_exchange_order_id or (current.ticket if current else None)
        if ticket is None:
            raise PositionGoneError("no MT5 position matches this stop")
        await self.amend_protection(
            request.replacement.symbol,
            wanted,
            stop_loss=request.replacement.trigger_price,
            take_profit=current.take_profit if current is not None else None,
        )
        return OrderAck(
            client_order_id=request.replacement.client_order_id,
            exchange_order_id=str(ticket),
            symbol=request.replacement.symbol,
            status=OrderStatus.OPEN,
            purpose=OrderPurpose.SL,
            stop_attached=True,
            submitted_at=utcnow(),
        )

    async def amend_protection(
        self,
        symbol: str,
        side: Side,
        *,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> None:
        """Move the position's stop and its one take-profit together.

        ``sl`` and ``tp`` are one ``TRADE_ACTION_SLTP`` request; MT5 treats a
        zero as "clear". The target manager's trailing used to update only the
        trade row because the bracket skipped one-TP venues entirely, so the
        venue stop stayed where the entry put it (trade 62, 2026-12-09).
        """
        ticket = await self._ticket_for(symbol, side)
        if ticket is None:
            ticket = await self._ticket_for(symbol, side, fresh=True)
        if ticket is None:
            raise PositionGoneError(f"no MT5 position in {symbol} to protect")
        status, result = await self._command(
            "modify",
            {
                "ticket": int(ticket),
                "sl": str(stop_loss) if stop_loss is not None else "0",
                "tp": str(take_profit) if take_profit is not None else "0",
            },
        )
        if status != "ok":
            raise InvalidOrderError(f"MT5 refused the protection change: {result.get('message')}")

    async def close_position(
        self,
        symbol: str,
        side: Side,
        *,
        client_order_id: str,
        amount: Decimal | None = None,
    ) -> OrderAck:
        # The ticket belongs to the *position* (BUY for a long), not to the
        # market order that closes it (SELL). Looking for the closing side
        # found nothing and every close answered "no MT5 position".
        ticket = await self._ticket_for(symbol, side)
        if ticket is None:
            # The cached snapshot is written by the heartbeat, which can be a
            # minute behind. A close issued seconds after the entry (trade 50,
            # 2026-12-08) then answered "no position" for a position that was
            # right there. Ask the terminal before believing the cache.
            ticket = await self._ticket_for(symbol, side, fresh=True)
        if ticket is None:
            raise PositionGoneError(f"no MT5 position in {symbol} to close")
        status, result = await self._command(
            "close",
            {
                "ticket": int(ticket),
                "volume": str(amount) if amount is not None else "0",
                "client_order_id": client_order_id,
            },
        )
        if status != "ok":
            raise InvalidOrderError(f"MT5 refused the close: {result.get('message')}")
        # The position ticket is not unique as an *order* id: the entry order
        # already owns it, and the unique index rightly refuses a second row.
        # A closing deal has its own order/deal ticket in the nested answer;
        # fall back to our client id when the terminal omits it.
        raw = result.get("result") or {}
        venue_order = raw.get("order") or raw.get("deal")
        return OrderAck(
            client_order_id=client_order_id,
            exchange_order_id=str(venue_order) if venue_order else client_order_id,
            symbol=symbol,
            status=OrderStatus.FILLED,
            purpose=OrderPurpose.CLOSE,
            filled=_dec_or_none(result.get("filled_volume")) or amount or Decimal("0"),
            average=_dec_or_none(result.get("price")),
            submitted_at=utcnow(),
            raw=result,
        )

    async def cancel_order(
        self,
        symbol: str,
        *,
        client_order_id: str,
        exchange_order_id: str | None = None,
    ) -> None:
        ticket = exchange_order_id
        if ticket is None:
            ticket = await self._ticket_for(symbol, OrderSide.BUY)
        if ticket is None:
            return
        status, result = await self._command(
            "cancel",
            {"ticket": int(ticket), "client_order_id": client_order_id},
        )
        if status != "ok":
            log.warning("mt5.cancel_failed", symbol=symbol, result=result)

    async def cancel_all(self, symbol: str) -> None:
        return None

    # ------------------------------------------------------------------ reads

    async def fetch_order(
        self,
        symbol: str,
        *,
        client_order_id: str,
        exchange_order_id: str | None = None,
    ) -> OrderSnapshot:
        """The terminal's answer for one order or position ticket.

        MT5 has no client-order-id query, so an id-less call resolves our own
        order row first and then asks the terminal by ticket. ``sync_account``
        carries both resting orders and positions; the two are different
        states, and a filled entry is a position with the entry ticket.
        """
        ticket = exchange_order_id
        if not ticket:
            async with self._uow.read_only() as uow:
                order = await uow.orders.get_by_client_id(
                    exchange_account_id=self.account_id,
                    client_order_id=client_order_id,
                )
                ticket = order.exchange_order_id if order is not None else None
        if not ticket or not str(ticket).isdigit():
            raise OrderNotFoundError(f"MT5 order {client_order_id} has no ticket")

        status, result = await self._command(
            "sync_account",
            {},
            wait_seconds=max(self._settings.mt5_command_timeout_seconds, 10),
        )
        if status != "ok":
            raise ExchangeUnavailableError(f"MT5 account sync failed: {result}")
        wanted = int(ticket)
        for row in result.get("orders") or ():
            if int(row.get("ticket") or 0) == wanted:
                return _order_snapshot(row, client_order_id=client_order_id)
        for row in result.get("positions") or ():
            if int(row.get("ticket") or 0) == wanted:
                return _position_snapshot(row, client_order_id=client_order_id)
        raise OrderNotFoundError(f"MT5 no longer reports order {client_order_id}")

    async def find_order_by_client_id(
        self, symbol: str, client_order_id: str
    ) -> OrderSnapshot | None:
        async with self._uow.read_only() as uow:
            order = await uow.orders.get_by_client_id(
                exchange_account_id=self.account_id,
                client_order_id=client_order_id,
            )
            ticket = order.exchange_order_id if order is not None else None
        if not ticket:
            return None
        try:
            return await self.fetch_order(
                symbol,
                client_order_id=client_order_id,
                exchange_order_id=ticket,
            )
        except OrderNotFoundError:
            return None

    async def fetch_open_orders(self, symbol: str | None = None) -> Sequence[OrderSnapshot]:
        status, result = await self._command(
            "sync_account",
            {},
            wait_seconds=max(self._settings.mt5_command_timeout_seconds, 10),
        )
        if status != "ok":
            return ()
        wanted = _clean_symbol(symbol) if symbol else None
        return tuple(
            _order_snapshot(row, client_order_id=str(row.get("comment") or ""))
            for row in result.get("orders") or ()
            if wanted is None or _clean_symbol(str(row.get("symbol") or "")) == wanted
        )

    async def fetch_my_trades(
        self, symbol: str | None = None, since: dt.datetime | None = None
    ) -> Sequence[FillSnapshot]:
        """The terminal's deals, including broker-made TP/SL executions.

        MT5 closes a position with a deal, not an order row we created. The deal
        carries the price, profit, commission, swap and the reason (4 stop,
        5 target); without it the reconciler booked a real close as
        `reconciled` with a zero P&L.
        """
        payload: dict[str, Any] = {"deals": True}
        if since is not None:
            payload["deals_since"] = int(since.timestamp())
        status, result = await self._command(
            "sync_account",
            payload,
            wait_seconds=max(self._settings.mt5_command_timeout_seconds, 10),
        )
        if status != "ok":
            raise ExchangeUnavailableError(f"MT5 deal history failed: {result}")
        wanted = _clean_symbol(symbol) if symbol else None
        out: list[FillSnapshot] = []
        for raw in result.get("deals") or ():
            raw_symbol = _clean_symbol(str(raw.get("symbol") or ""))
            if not raw_symbol or (wanted is not None and raw_symbol != wanted):
                continue
            amount = Decimal(str(raw.get("volume") or "0"))
            if amount <= ZERO:
                continue
            when = dt.datetime.fromtimestamp(int(raw.get("time") or 0), dt.UTC)
            if since is not None and when < since:
                continue
            side = OrderSide.BUY if str(raw.get("type", "")).upper() == "BUY" else OrderSide.SELL
            entry = int(raw.get("entry") or 0)
            is_close = entry in (1, 2)
            position_side = (
                (Side.SHORT if side is OrderSide.BUY else Side.LONG)
                if is_close
                else (Side.LONG if side is OrderSide.BUY else Side.SHORT)
            )
            reason = int(raw.get("reason") or 0)
            venue_type = "TAKE_PROFIT" if reason == 5 else "STOP" if reason == 4 else "MARKET"
            # MT5 reports costs as negative amounts, and a swap can be a credit.
            # ``fees_paid`` is a positive cost everywhere else, so carry the net
            # cost and never a negative fee.
            charged = -sum(
                (Decimal(str(raw.get(key) or "0")) for key in ("commission", "swap", "fee")),
                Decimal("0"),
            )
            comment = str(raw.get("comment") or "")
            order = raw.get("order")
            position = raw.get("position")
            out.append(
                FillSnapshot(
                    exchange_trade_id=str(raw.get("ticket")),
                    exchange_order_id=str(order) if order else None,
                    client_order_id=comment if comment.startswith("sst-") else None,
                    symbol=raw_symbol,
                    side=side,
                    price=Decimal(str(raw.get("price") or "0")),
                    amount=amount,
                    fee=charged if charged > ZERO else ZERO,
                    realized_pnl=_dec_or_none(raw.get("profit")),
                    timestamp=when,
                    position_side=position_side,
                    position_id=str(position) if position else None,
                    venue_order_type=venue_type,
                )
            )
        return tuple(out)

    # ------------------------------------------------------------------ streams

    def stream_orders(self) -> AsyncIterator[OrderSnapshot]:
        raise NotSupportedError("MT5 v1 has no order stream; the reconciler polls the bridge")

    def stream_fills(self) -> AsyncIterator[FillSnapshot]:
        raise NotSupportedError("MT5 v1 has no fill stream; the reconciler polls the bridge")

    def stream_positions(self) -> AsyncIterator[PositionSnapshot]:
        raise NotSupportedError("MT5 v1 has no position stream; the reconciler polls the bridge")

    def stream_balance(self) -> AsyncIterator[Balance]:
        raise NotSupportedError("MT5 v1 has no balance stream; the reconciler polls the bridge")

    # ------------------------------------------------------------------ transport

    async def _command(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        wait_seconds: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        command_uid = str(uuid.uuid4())
        now = utcnow()
        async with self._uow() as uow:
            link = await uow.mt5_links.get_for_update(self._link_id)
            if link is None:
                raise ExchangeUnavailableError("the bridge link no longer exists")
            if link.status.value == "revoked":
                raise ExchangeUnavailableError("the bridge link is revoked")
            # The counter is the allocator, but rows written out of band can
            # leave it behind; the unique (link_id, seq) then turns every new
            # command into a 500. Take the higher of the counter and max+1.
            highest = await uow.mt5_commands.max_seq(self._link_id)
            seq = max(int(link.next_seq), highest + 1)
            link.next_seq = seq + 1
            uow.session.add(
                Mt5Command(
                    owner_id=self._owner_id,
                    link_id=self._link_id,
                    command_uid=command_uid,
                    seq=seq,
                    kind=Mt5CommandKind(kind),
                    payload=payload,
                    status=Mt5CommandStatus.PENDING,
                    expires_at=now + dt.timedelta(seconds=self._settings.mt5_command_ttl_seconds),
                )
            )

        deadline = time.monotonic() + (wait_seconds or self._settings.mt5_command_timeout_seconds)
        while time.monotonic() < deadline:
            async with self._uow.read_only() as uow:
                row = await uow.mt5_commands.get_by_uid(command_uid)
                state = row.status.value if row is not None else None
                result = dict(row.result or {}) if row is not None else {}
            if state == "ok":
                return "ok", result
            if state in ("rejected", "error"):
                return state, result
            if state == "expired":
                raise AmbiguousResultError("the bridge did not claim the command before it expired")
            await asyncio.sleep(0.25)

        async with self._uow() as uow:
            row = await uow.mt5_commands.get_by_uid(command_uid)
            if row is not None:
                row.status = Mt5CommandStatus.UNKNOWN
                row.completed_at = utcnow()
        raise AmbiguousResultError(
            f"no bridge result for command {command_uid} within the timeout; not resent"
        )

    async def _ticket_for(
        self, symbol: str, side: OrderSide | Side, *, fresh: bool = False
    ) -> str | None:
        if fresh:
            wanted = Side.LONG if side in (OrderSide.BUY, Side.LONG) else Side.SHORT
            live = await self.fetch_positions([symbol], fresh=True)
            for position in live:
                if position.side is wanted and position.ticket is not None:
                    return str(position.ticket)
            return None
        async with self._uow.read_only() as uow:
            link = await uow.mt5_links.get(self._link_id)
            cached = (
                list(link.account_snapshot.get("positions", []))
                if link is not None and link.account_snapshot
                else []
            )
        want = _clean_symbol(_broker_symbol(self._specs, symbol))
        want_side = "BUY" if side in (OrderSide.BUY, Side.LONG) else "SELL"
        for raw in cached:
            if _clean_symbol(str(raw.get("symbol") or "")) != want:
                continue
            if str(raw.get("type", "")).upper() != want_side:
                continue
            ticket = raw.get("ticket")
            return str(ticket) if ticket is not None else None
        return None


def _clean_symbol(value: str) -> str:
    return _SYMBOL_CLEAN.sub("", value.upper())


#: Canonical base -> broker names for instruments the parser spells in ccxt's
#: crypto vocabulary. Aron lists WTI crude as ``WTIUSD.``; the signal calls it
#: ``USOIL``. Without this alias the candidate list asks for ``USOILUSD`` and
#: ``USOILUSDT``, neither of which the terminal publishes.
_SYMBOL_ALIASES: dict[str, tuple[str, ...]] = {
    "USOIL": ("WTIUSD", "USOIL", "XTIUSD", "CRUDOIL"),
    "WTI": ("WTIUSD", "USOIL", "XTIUSD", "CRUDOIL"),
    "UKOIL": ("BRENTUSD", "UKOIL", "XBRUSD"),
    "BRENT": ("BRENTUSD", "UKOIL", "XBRUSD"),
    # Aron lists the Nasdaq 100 as NDXUSD. and the S&P 500 as SPXUSD.; signal
    # channels spell them NAS100 / NASDAQ / USTEC and US500 / SPX500 / SPX.
    "NAS100": ("NDXUSD",),
    "NASDAQ": ("NDXUSD",),
    "USTEC": ("NDXUSD",),
    "NDX100": ("NDXUSD",),
    "US100": ("NDXUSD",),
    "US500": ("SPXUSD",),
    "SPX500": ("SPXUSD",),
    "SPX": ("SPXUSD",),
}


def _symbol_candidates(symbol: str) -> tuple[str, ...]:
    """Broker names to try for a canonical signal symbol.

    Signals are canonicalised in ccxt's crypto vocabulary
    (``XAU/USD:USDT``), while MT5 reports the broker's own name
    (``XAUUSD``). **A USDT quote is the crypto spelling of a USD instrument on
    an MT5 broker**, so base+USD is tried before base+USDT: an Aron account
    lists both ``XAUUSD.`` and ``XAUUSDT.``, and the first has the gold feed
    while the second is a synthetic with no quote. Then base+quote, the bare
    base for indices, and the cleaned canonical form last.
    """
    cleaned = _clean_symbol(symbol)
    out: list[str] = []
    base = quote = ""
    if "/" in symbol:
        pair = symbol.split(":", 1)[0]
        base, _, quote = pair.partition("/")
        if base and quote:
            if quote in ("USDT", "USDC"):
                out.append(_clean_symbol(base + "USD"))
            out.append(_clean_symbol(base + quote))
    if not out:
        out.append(cleaned)
    if base:
        out.extend(_clean_symbol(alias) for alias in _SYMBOL_ALIASES.get(base, ()))
        out.append(_clean_symbol(base))
    out.append(cleaned)
    return tuple(dict.fromkeys(name for name in out if name))


def _broker_symbol(specs: Mapping[str, SymbolSpec], symbol: str) -> str:
    """The terminal's exact name, suffix included.

    ``_clean_symbol`` removes the dot Aron puts on ``EURUSD.``, which is fine
    for matching a snapshot but fatal for ``symbol_info_tick`` and
    ``order_send``: the terminal wants the name it published, not our key.
    """
    return specs[_resolve_symbol(specs, symbol)].exchange_symbol


def _resolve_symbol(specs: Mapping[str, SymbolSpec], symbol: str) -> str:
    """The broker's key for a canonical symbol, or a clear refusal.

    Exact matches win. A broker that suffixes its symbols (``EURUSD.a``,
    ``EURUSDm``) is matched by prefix, but only for a candidate with a quote
    in it, so ``XAU`` cannot silently become ``XAUUSD``.
    """
    candidates = _symbol_candidates(symbol)
    for key in candidates:
        if key in specs and specs[key].is_active:
            return key
    for key in candidates:
        # Prefix matching is for a broker suffix on a quote-paired symbol
        # (EURUSD -> EURUSDm / EURUSD.a). A bare base like US30 is exact-only:
        # prefixing it matched US30YTBond. (the 30-year bond) for the US30 index
        # on the live Aron account and the price request then failed.
        if len(key) < 6:
            continue
        prefixed = [name for name in specs if name.startswith(key) and specs[name].is_active]
        if prefixed:
            return min(prefixed, key=len)
    raise SymbolNotSupportedError(
        f"MT5 does not report a symbol matching {symbol!r} (tried {', '.join(candidates)})"
    )


def _dec_or_none(value: Any) -> Decimal | None:
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _magic(client_order_id: str) -> int:
    return int(hashlib.sha256(client_order_id.encode()).hexdigest()[:8], 16) % 2_000_000_000


def _order_type(value: OrderType) -> str:
    return {
        OrderType.MARKET: "MARKET",
        OrderType.LIMIT: "LIMIT",
        OrderType.STOP_MARKET: "STOP",
        OrderType.STOP_LIMIT: "STOP_LIMIT",
    }.get(value, "MARKET")


def _order_snapshot(row: dict[str, Any], *, client_order_id: str) -> OrderSnapshot:
    return OrderSnapshot(
        client_order_id=client_order_id or str(row.get("comment") or "") or None,
        exchange_order_id=str(row.get("ticket")) if row.get("ticket") is not None else None,
        symbol=_clean_symbol(str(row.get("symbol") or "")),
        status=OrderStatus.OPEN,
        side=OrderSide.BUY if str(row.get("type") or "").upper() == "BUY" else OrderSide.SELL,
        order_type={
            "LIMIT": OrderType.LIMIT,
            "STOP": OrderType.STOP_MARKET,
            "STOP_LIMIT": OrderType.STOP_LIMIT,
        }.get(str(row.get("order_type") or "LIMIT").upper(), OrderType.LIMIT),
        amount=_dec_or_none(row.get("volume")) or Decimal("0"),
        filled=Decimal("0"),
        price=_dec_or_none(row.get("price_open")),
        raw=dict(row),
    )


def _position_snapshot(row: dict[str, Any], *, client_order_id: str) -> OrderSnapshot:
    volume = _dec_or_none(row.get("volume")) or Decimal("0")
    return OrderSnapshot(
        client_order_id=client_order_id or str(row.get("comment") or "") or None,
        exchange_order_id=str(row.get("ticket")) if row.get("ticket") is not None else None,
        symbol=_clean_symbol(str(row.get("symbol") or "")),
        status=OrderStatus.FILLED,
        side=OrderSide.BUY if str(row.get("type") or "").upper() == "BUY" else OrderSide.SELL,
        order_type=OrderType.MARKET,
        amount=volume,
        filled=volume,
        average=_dec_or_none(row.get("price_open")),
        raw=dict(row),
    )


def _spec_from_ea(raw: dict[str, Any], name: str, settle: str) -> SymbolSpec:
    tick = Decimal(str(raw.get("tick_size") or raw.get("point") or "0.00001"))
    digits = int(raw.get("digits") or 5)
    step = Decimal(str(raw.get("volume_step") or "0.01"))
    contract = Decimal(str(raw.get("contract_size") or "100000"))
    tick_value = _dec_or_none(raw.get("tick_value"))
    pip = _dec_or_none(raw.get("pip_size")) or (tick * 10 if digits > 2 else tick)
    base, quote = _split_symbol(name)
    if (tick_value is None or tick_value <= ZERO) and quote.upper() == "USD":
        # The live terminal can report trade_tick_value 0 for a symbol that is
        # not in Market Watch. Aron's live XAUUSD did, and every sizing attempt
        # died as invalid_stop although the stop was on the right side. For a
        # USD-quoted instrument the per-tick value is contract_size * tick.
        tick_value = contract * tick
    instrument = InstrumentKind.METAL if base in ("XAU", "XAG") else InstrumentKind.FOREX
    raw_mode = raw.get("trade_mode")
    try:
        trade_mode = int(raw_mode) if raw_mode is not None else 4
    except (TypeError, ValueError):
        trade_mode = 4
    # 0 disabled, 3 close-only: this account cannot open a new position.
    is_active = trade_mode not in (0, 3)
    try:
        stops = int(raw.get("stops_level") or 0)
    except (TypeError, ValueError):
        stops = 0
    point = _dec_or_none(raw.get("point")) or tick
    return SymbolSpec(
        symbol=name,
        exchange_symbol=str(raw.get("symbol") or name),
        base=base,
        quote=quote or settle,
        settle=settle,
        tick_size=tick,
        step_size=step,
        contract_size=contract,
        tick_value=tick_value,
        instrument_kind=instrument,
        pip_size=pip,
        min_stop_distance=point * max(0, stops),
        min_qty=_dec_or_none(raw.get("volume_min")) or Decimal("0.01"),
        max_qty=_dec_or_none(raw.get("volume_max")),
        max_leverage=None,
        is_active=is_active,
        fetched_at=utcnow(),
    )


def _split_symbol(name: str) -> tuple[str, str]:
    if name.startswith("XAU"):
        return "XAU", name[3:6] or "USD"
    if name.startswith("XAG"):
        return "XAG", name[3:6] or "USD"
    if len(name) >= 6:
        return name[:3], name[3:6]
    return name, ""
