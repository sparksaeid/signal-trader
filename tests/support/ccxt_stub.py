"""A ccxt-shaped stub venue.

Used by the adapter unit tests and by the contract suite, from one definition:
two copies of a stub drift, and then the two suites are quietly testing
different things.

The responses are the shapes ccxt actually returns -- taken from the sample
payloads in ccxt's own ``bingx.py`` and from the demo account this project is
built against -- so parsing is exercised against reality rather than against
what the parser happens to expect.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import ccxt

from src.domain.enums import PositionMode
from src.exchanges.ccxt_base import AdapterConfig, CcxtAdapter
from src.exchanges.resilience import RateLimits, Resilience, RetryPolicy

SYMBOL = "BTC/USDT:USDT"

SYMBOL = "BTC/USDT:USDT"

#: Real BingX numbers, from the demo account this project is built against.
BTC_MARKET: dict[str, Any] = {
    "id": "BTC-USDT",
    "symbol": SYMBOL,
    "base": "BTC",
    "quote": "USDT",
    "settle": "USDT",
    "swap": True,
    "active": True,
    "contractSize": 1.0,
    "precision": {"price": 0.1, "amount": 0.0001},
    "limits": {
        "amount": {"min": 0.0001, "max": 10000.0},
        "cost": {"min": 2.0, "max": None},
        "leverage": {"max": 125},
    },
}


class FakeExchange:
    """A ccxt-shaped stub. Records calls; answers with real response shapes."""

    def __init__(self, options: dict[str, Any] | None = None) -> None:
        self.options = options or {}
        # ccxt's own attribute name, so it is camelCase here too.
        self.precisionMode = ccxt.TICK_SIZE
        self.has: dict[str, Any] = {
            "createOrder": True,
            "createOrderWithTakeProfitAndStopLoss": True,
            "createStopOrder": True,
            "createTriggerOrder": True,
            "createOrders": True,
            "cancelAllOrders": True,
            "setLeverage": True,
            "setMarginMode": True,
            "setPositionMode": True,
            "fetchPositions": True,
            "fetchPositionMode": True,
            "fetchClosedOrders": True,
            "fetchCanceledOrders": True,
        }
        self.urls: dict[str, Any] = {"test": {"swap": "https://open-api-vst.bingx.com"}}
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.sandbox = False
        #: BingX demo accounts arrive in hedge mode, which this system cannot use.
        self.hedged = False

        self.markets: dict[str, Any] = {
            SYMBOL: BTC_MARKET,
            # Not a swap: must be skipped.
            "BTC/USDT": {**BTC_MARKET, "symbol": "BTC/USDT", "swap": False},
            # No usable grid: must be skipped rather than defaulted.
            "GRID/USDT:USDT": {
                **BTC_MARKET,
                "symbol": "GRID/USDT:USDT",
                "precision": {"price": None, "amount": None},
            },
        }
        self.balance: dict[str, Any] = {
            "VST": {"free": 99_000.0, "used": 1000.0, "total": 100_000.0},
            "USDT": {"free": 0.0, "used": 0.0, "total": 0.0},
            "total": {"VST": 100_000.0, "USDT": 0.0},
            "info": {"data": [{"asset": "VST", "balance": "100000", "equity": "100123.45"}]},
        }
        self.positions: list[dict[str, Any]] = []
        self.open_orders: list[dict[str, Any]] = []
        self.closed_orders: list[dict[str, Any]] = []
        self.canceled_orders: list[dict[str, Any]] = []
        self.my_trades: list[dict[str, Any]] = []
        #: Raised by the next create_order, once.
        self.raise_on_create: BaseException | None = None
        self.raise_on_cancel: BaseException | None = None
        self.next_order_id = 1000

    def describe(self) -> dict[str, Any]:
        return {"has": self.has, "urls": self.urls}

    def set_sandbox_mode(self, enabled: bool) -> None:
        self.sandbox = enabled

    async def close(self) -> None:
        self.calls.append(("close", ()))

    async def load_markets(self, reload: bool = False) -> dict[str, Any]:
        self.calls.append(("load_markets", (reload,)))
        return self.markets

    async def fetch_time(self) -> int:
        self.calls.append(("fetch_time", ()))
        import time

        return int(time.time() * 1000)

    async def fetch_balance(self) -> dict[str, Any]:
        self.calls.append(("fetch_balance", ()))
        return self.balance

    async def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        self.calls.append(("fetch_ticker", (symbol,)))
        return {"last": 72_286.0, "info": {"markPrice": "72280.5"}}

    async def fetch_positions(self, symbols: Sequence[str] | None = None) -> list[dict[str, Any]]:
        self.calls.append(("fetch_positions", (tuple(symbols) if symbols else None,)))
        return self.positions

    async def create_order(
        self,
        symbol: str,
        order_type: str,
        side: str,
        amount: float,
        price: float | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.calls.append(("create_order", (symbol, order_type, side, amount, price, params or {})))
        if self.raise_on_create is not None:
            error, self.raise_on_create = self.raise_on_create, None
            raise error
        self.next_order_id += 1
        return {
            "id": str(self.next_order_id),
            "clientOrderId": (params or {}).get("clientOrderId"),
            "symbol": symbol,
            "type": order_type,
            "side": side,
            "status": "open",
            "amount": amount,
            "filled": 0.0,
            "price": price,
            "timestamp": 1_755_000_000_000,
            "info": {"orderId": str(self.next_order_id)},
        }

    async def cancel_order(
        self, order_id: str, symbol: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.calls.append(("cancel_order", (order_id, symbol, params or {})))
        if self.raise_on_cancel is not None:
            error, self.raise_on_cancel = self.raise_on_cancel, None
            raise error
        return {"id": order_id, "status": "canceled"}

    async def cancel_all_orders(self, symbol: str) -> dict[str, Any]:
        self.calls.append(("cancel_all_orders", (symbol,)))
        return {}

    async def fetch_order(
        self, order_id: str, symbol: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.calls.append(("fetch_order", (order_id, symbol, params or {})))
        for order in (*self.open_orders, *self.closed_orders, *self.canceled_orders):
            if order.get("id") == order_id:
                return order
        raise ccxt.OrderNotFound(f"no order {order_id}")

    async def fetch_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        self.calls.append(("fetch_open_orders", (symbol,)))
        return self.open_orders

    async def fetch_closed_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        self.calls.append(("fetch_closed_orders", (symbol,)))
        return self.closed_orders

    async def fetch_canceled_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        self.calls.append(("fetch_canceled_orders", (symbol,)))
        return self.canceled_orders

    async def fetch_my_trades(
        self,
        symbol: str | None = None,
        since: int | None = None,
        limit: int | None = None,
        params: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        self.calls.append(("fetch_my_trades", (symbol, since, limit, params or {})))
        return self.my_trades

    async def set_leverage(
        self, leverage: int, symbol: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        self.calls.append(("set_leverage", (leverage, symbol, params or {})))
        return {}

    async def set_margin_mode(self, mode: str, symbol: str) -> dict[str, Any]:
        self.calls.append(("set_margin_mode", (mode, symbol)))
        raise ccxt.MarginModeAlreadySet("already isolated")

    async def set_position_mode(self, hedged: bool) -> dict[str, Any]:
        self.calls.append(("set_position_mode", (hedged,)))
        self.hedged = hedged
        return {}

    async def fetch_position_mode(self, symbol: str | None = None) -> dict[str, Any]:
        self.calls.append(("fetch_position_mode", (symbol,)))
        return {"hedged": self.hedged, "info": {}}


def make_adapter(
    cls: type[CcxtAdapter] = CcxtAdapter, exchange_id: str = "bingx", **config_kwargs: Any
) -> tuple[CcxtAdapter, FakeExchange]:
    """An adapter wired to a stub, with retry and rate limiting out of the way.

    **The fake agrees with the config about position mode.** `start()` now asks
    the venue which mode the account is in and believes the answer, because the
    venue is the authority on the order shape and a row that disagrees is every
    order being rejected. A stub that declared hedge while reporting one-way
    would be modelling exactly the broken state, in every test -- which is the
    fiction that hid the bug in the first place. A test that wants the
    disagreement sets `fake.hedged` itself, and says so.
    """
    fake = FakeExchange()
    fake.hedged = config_kwargs.get("position_mode", PositionMode.ONEWAY) is PositionMode.HEDGE

    class Wired(cls):  # type: ignore[valid-type,misc]
        def _build_client(self, module: Any) -> Any:
            return fake

    config = AdapterConfig(
        account_id=1,
        exchange_id=exchange_id,
        api_key="key",
        api_secret="secret",
        demo=True,
        **config_kwargs,
    )
    adapter = Wired(
        config,
        resilience=Resilience(
            venue=exchange_id,
            account_id=1,
            limits=RateLimits(public_per_second=1000, read_per_second=1000, order_per_second=1000),
            retry=RetryPolicy(attempts=1),
        ),
    )
    return adapter, fake


def calls_named(fake: FakeExchange, name: str) -> list[tuple[Any, ...]]:
    return [args for called, args in fake.calls if called == name]
