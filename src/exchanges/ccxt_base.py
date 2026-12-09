"""Everything that is the same on every ccxt venue.

A venue-specific adapter subclasses this and overrides only what is genuinely
different. That is the whole argument for ADR-003's port: the differences turn
out to be small and nameable -- a parameter name, a required ``side`` on
``setLeverage``, where equity hides in the raw payload -- while the parts that
are easy to get wrong are written once here.

Three things in this file are worth reading closely.

**Error normalisation is direction-aware.** The same ccxt ``RequestTimeout``
means "try again" on a read and "we do not know whether an order exists" on a
write. It is the single most consequential distinction in the whole exchange
layer, so it is a parameter of :func:`normalize_error` rather than something the
caller is trusted to remember.

**Every number crosses this boundary as a ``Decimal``.** ccxt hands back floats.
They are converted through ``str()`` -- the shortest representation that
round-trips -- at the edge, and no float is stored, compared or arithmetic'd
anywhere above it.

**Nothing is retried that could place an order twice.** Reads go through
``Resilience.read``, writes through ``Resilience.write``, and the two are not
interchangeable.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar

import ccxt
import ccxt.async_support as ccxt_async
import ccxt.pro as ccxt_pro

from src.config.logging import get_logger
from src.domain.enums import (
    MarginMode,
    OrderPurpose,
    OrderSide,
    OrderStatus,
    OrderType,
    PositionMode,
    Side,
)
from src.exchanges.capabilities import Capabilities, from_ccxt
from src.exchanges.errors import (
    AmbiguousResultError,
    AuthError,
    ExchangeError,
    ExchangeUnavailableError,
    InsufficientFundsError,
    InvalidOrderError,
    NotSupportedError,
    OrderNotFoundError,
    PermissionDeniedError,
    PositionGoneError,
    RateLimitedError,
    SymbolNotSupportedError,
    TransientExchangeError,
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
    LegFailure,
    OrderAck,
    ProtectiveRequest,
    StopSpec,
    TriggerBy,
)
from src.exchanges.resilience import EndpointClass, Resilience
from src.runtime.dns import install_system_resolver

log = get_logger(__name__)

ZERO = Decimal(0)

#: Above this the venue will start rejecting signed requests, and the error it
#: returns looks like bad credentials rather than a clock problem.
MAX_CLOCK_SKEW_MS = 1000.0


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

#: Most specific first. ``PermissionDenied`` is an ``AuthenticationError``,
#: ``OrderNotFound`` is an ``InvalidOrder``, ``RateLimitExceeded`` is a
#: ``NetworkError`` -- so the order of this list is the mapping.
_ERROR_MAP: tuple[tuple[type[BaseException], type[ExchangeError]], ...] = (
    (ccxt.PermissionDenied, PermissionDeniedError),
    (ccxt.AuthenticationError, AuthError),
    (ccxt.InsufficientFunds, InsufficientFundsError),
    (ccxt.OrderNotFound, OrderNotFoundError),
    (ccxt.InvalidOrder, InvalidOrderError),
    (ccxt.BadSymbol, SymbolNotSupportedError),
    (ccxt.NotSupported, NotSupportedError),
    (ccxt.RateLimitExceeded, RateLimitedError),
    (ccxt.DDoSProtection, RateLimitedError),
    (ccxt.OnMaintenance, ExchangeUnavailableError),
    (ccxt.ExchangeNotAvailable, ExchangeUnavailableError),
)

#: Failures where the request may or may not have reached the venue. On a read
#: they are simply retryable; on a write they are the ambiguous case.
_UNCERTAIN: tuple[type[BaseException], ...] = (
    ccxt.RequestTimeout,
    ccxt.NetworkError,
    asyncio.TimeoutError,
    ConnectionError,
)


#: A venue banning this key's requests for a while, which ccxt raises as a plain
#: ``OperationFailed`` -- unmapped, so it read as a terminal error and every loop
#: simply asked again on its next tick, inside the ban. BingX's is 100410:
#: ``{"code":100410,"msg":"...disabled period and will be unblocked after
#: 1789329977680","timestamp":1789329909683}``.
_BANNED = re.compile(r'"code"\s*:\s*100410\b')
#: BingX refusing a reduce-only order for a position that is no longer there.
#: The code *and* the sentence: BingX reuses codes (see ``bingx.py``), and a
#: stop wrongly believed unnecessary is the costliest misreading there is.
_POSITION_GONE = re.compile(r'"code"\s*:\s*109420\b.*position not exist', re.IGNORECASE)
_UNBLOCKED_AT = re.compile(r"unblocked after (\d{13})")
_VENUE_NOW = re.compile(r'"timestamp"\s*:\s*(\d{13})')
#: How long to stay away when the venue says "rate limited" and not until when.
DEFAULT_BAN_SECONDS = 30.0


def _ban_seconds(message: str) -> float:
    """How long the ban has left, measured on the venue's clock when it sent one.

    The unblock instant is the venue's; subtracting the venue's own timestamp
    from it is immune to our clock being out, which on the old server it was.
    """
    unblocked = _UNBLOCKED_AT.search(message)
    if unblocked is None:
        return DEFAULT_BAN_SECONDS
    sent = _VENUE_NOW.search(message)
    now_ms = int(sent.group(1)) if sent else time.time() * 1000
    return max((int(unblocked.group(1)) - now_ms) / 1000, 1.0)


def normalize_error(exc: BaseException, *, venue: str, mutating: bool) -> ExchangeError:
    """Translate a ccxt exception into this project's vocabulary.

    ``mutating`` is not a convenience. A timeout on ``fetch_balance`` is a blip;
    the identical exception on ``create_order`` means an order may be live that
    we have no record of, and the two must never be handled the same way. Every
    call site therefore has to say which it is.
    """
    if isinstance(exc, ExchangeError):
        return exc

    message = f"{type(exc).__name__}: {exc}"

    if isinstance(exc, ccxt.BaseError) and _BANNED.search(message):
        # A refusal, not an ambiguity, even on a write: the venue answered.
        return RateLimitedError(message, venue=venue, retry_after=_ban_seconds(message))

    if isinstance(exc, ccxt.BaseError) and _POSITION_GONE.search(message):
        return PositionGoneError(message, venue=venue)

    for ccxt_type, our_type in _ERROR_MAP:
        if isinstance(exc, ccxt_type):
            error = our_type(message, venue=venue)
            if isinstance(error, RateLimitedError):
                retry_after = _retry_after_from(exc)
                if retry_after is not None:
                    error.context["retry_after"] = retry_after
            return error

    if isinstance(exc, _UNCERTAIN):
        if mutating:
            return AmbiguousResultError(
                f"{message} -- the request may already have taken effect; "
                "resolve it by client order id rather than retrying",
                venue=venue,
            )
        return TransientExchangeError(message, venue=venue)

    if isinstance(exc, ccxt.BaseError):
        # An unmapped ccxt error. Terminal by default: guessing "retryable"
        # about an error we have not classified is how a rejection becomes a
        # loop.
        return ExchangeError(message, venue=venue)

    return ExchangeError(message, venue=venue)


def _retry_after_from(exc: BaseException) -> float | None:
    """Pull a Retry-After out of a rate-limit error when the venue sent one."""
    seconds = getattr(exc, "retry_after", None)
    if isinstance(seconds, int | float) and seconds > 0:
        return float(seconds)
    return None


# ---------------------------------------------------------------------------
# Conversions
# ---------------------------------------------------------------------------


def to_decimal(value: Any, default: Decimal | None = None) -> Decimal | None:
    """ccxt hands back floats; nothing above this layer is allowed to see one.

    Via ``str()`` deliberately: ``repr`` of a float is the shortest string that
    round-trips, so ``Decimal(str(0.1))`` is ``0.1`` while ``Decimal(0.1)`` is
    ``0.1000000000000000055511151231257827021181583404541015625``.
    """
    if value is None or value == "":
        return default
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return default


def decimal_or_zero(value: Any) -> Decimal:
    result = to_decimal(value, ZERO)
    return result if result is not None else ZERO


#: ccxt's order statuses are a small closed set; ours is larger because it also
#: covers states that exist only on our side of the wire.
_STATUS_MAP: dict[str, OrderStatus] = {
    "open": OrderStatus.OPEN,
    "closed": OrderStatus.FILLED,
    "canceled": OrderStatus.CANCELLED,
    "cancelled": OrderStatus.CANCELLED,
    "expired": OrderStatus.EXPIRED,
    "rejected": OrderStatus.REJECTED,
}


def to_order_status(raw_status: Any, *, filled: Decimal, amount: Decimal) -> OrderStatus:
    """Map ccxt's status, refining ``open`` into partially-filled where it is.

    An unknown status becomes ``UNKNOWN`` rather than a guess: the reconciler
    knows what to do with a question mark, and a wrong answer here would let a
    live order be treated as finished.
    """
    status = _STATUS_MAP.get(str(raw_status).lower()) if raw_status else None
    if status is None:
        return OrderStatus.UNKNOWN
    if status is OrderStatus.OPEN and filled > ZERO and filled < amount:
        return OrderStatus.PARTIALLY_FILLED
    return status


def to_datetime(milliseconds: Any) -> datetime | None:
    value = to_decimal(milliseconds)
    if value is None or value <= ZERO:
        return None
    return datetime.fromtimestamp(float(value) / 1000.0, tz=UTC)


def _precision_to_step(value: Any, *, tick_size_mode: bool) -> Decimal:
    """Turn ccxt's ``precision`` into an actual step.

    ccxt reports precision two different ways depending on the venue, and the
    library tells you which via ``precisionMode``. BingX uses ``TICK_SIZE``, so
    ``0.1`` means a tenth. A venue on ``DECIMAL_PLACES`` reports ``1`` for the
    same thing. Reading one as the other is off by orders of magnitude.
    """
    number = to_decimal(value)
    if number is None or number <= ZERO:
        return ZERO
    if tick_size_mode:
        return number
    return Decimal(1).scaleb(-int(number))


def market_to_spec(
    symbol: str, market: Mapping[str, Any], *, tick_size_mode: bool, at: datetime
) -> SymbolSpec | None:
    """One ccxt market dict as a :class:`SymbolSpec`, or ``None`` if untradable.

    Module-level rather than a method because the paper adapter reads the same
    public market data through the same conversion. Paper and live agreeing on
    tick size and minimum notional is the difference between a paper run that
    proves something and one that only looks like it does.
    """
    precision = market.get("precision") or {}
    limits = market.get("limits") or {}
    amount_limits = limits.get("amount") or {}
    cost_limits = limits.get("cost") or {}
    leverage_limits = limits.get("leverage") or {}

    tick = _precision_to_step(precision.get("price"), tick_size_mode=tick_size_mode)
    step = _precision_to_step(precision.get("amount"), tick_size_mode=tick_size_mode)
    if tick <= ZERO or step <= ZERO:
        # Without a grid nothing can be rounded, so the symbol is not tradable
        # and pretending otherwise would be the reference project's bug.
        return None

    max_leverage = to_decimal(leverage_limits.get("max"))
    return SymbolSpec(
        symbol=symbol,
        exchange_symbol=str(market.get("id") or symbol),
        base=str(market.get("base") or ""),
        quote=str(market.get("quote") or ""),
        settle=str(market.get("settle") or market.get("quote") or ""),
        tick_size=tick,
        step_size=step,
        contract_size=to_decimal(market.get("contractSize"), Decimal(1)) or Decimal(1),
        min_qty=to_decimal(amount_limits.get("min")),
        max_qty=to_decimal(amount_limits.get("max")),
        min_notional=to_decimal(cost_limits.get("min")),
        max_notional=to_decimal(cost_limits.get("max")),
        max_leverage=int(max_leverage) if max_leverage else None,
        is_active=bool(market.get("active", True)),
        fetched_at=at,
    )


def swap_specs(
    markets: Mapping[str, Any], *, tick_size_mode: bool, at: datetime
) -> dict[str, SymbolSpec]:
    """Every tradable swap market in a ccxt ``load_markets`` result."""
    specs: dict[str, SymbolSpec] = {}
    for symbol, market in markets.items():
        if not market.get("swap"):
            continue
        spec = market_to_spec(symbol, market, tick_size_mode=tick_size_mode, at=at)
        if spec is not None:
            specs[symbol] = spec
    return specs


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AdapterConfig:
    """Everything needed to build one venue client for one account."""

    account_id: int
    exchange_id: str
    api_key: str
    api_secret: str
    password: str | None = None
    #: How the venue account is configured. Not a preference: in hedge mode a
    #: venue expects a position side on every order and rejects anything else,
    #: and in one-way mode it rejects the position side. There is no request
    #: shape that works in both, so the adapter has to be told which one it is
    #: talking to.
    position_mode: PositionMode = PositionMode.ONEWAY
    #: BingX demo (VST) and any venue testnet. ccxt swaps the hostname.
    demo: bool = False
    #: From :func:`src.net.http.ccxt_proxy_kwargs` -- never assembled here, so
    #: the "one place builds clients" rule holds for ccxt too.
    proxy_kwargs: Mapping[str, str] = field(default_factory=dict)
    timeout_ms: int = 20_000
    #: Generous, because a signed request that arrives outside the window is
    #: rejected with an error that reads like bad credentials.
    recv_window_ms: int = 10_000
    enable_websocket: bool = True

    def __repr__(self) -> str:  # pragma: no cover - trivial, but load-bearing
        return (
            f"AdapterConfig(account_id={self.account_id}, exchange_id={self.exchange_id!r}, "
            f"demo={self.demo}, api_key='***', api_secret='***')"
        )


# ---------------------------------------------------------------------------
# The adapter
# ---------------------------------------------------------------------------


class CcxtAdapter:
    """A generic ccxt implementation of :class:`~src.exchanges.port.ExchangeAdapter`.

    Holds **two** ccxt instances: ``async_support`` for REST and ``pro`` for
    WebSockets. Sharing one would let a WebSocket reconnect storm stall the REST
    calls that place and cancel orders, which is precisely the moment they matter
    most.
    """

    #: Set by subclasses; also the ccxt exchange id.
    venue: ClassVar[str] = ""

    def __init__(
        self,
        config: AdapterConfig,
        *,
        resilience: Resilience | None = None,
        capability_overrides: Mapping[str, Any] | None = None,
    ) -> None:
        self.config = config
        self.code = config.exchange_id
        self.account_id = config.account_id
        #: What the account row says, and what the venue actually reports.
        #:
        #: They are two different facts and conflating them is what made every
        #: order fail. `position_mode` is the one orders are shaped with, and it
        #: follows the venue -- see `_adopt_position_mode`.
        self.declared_position_mode = config.position_mode
        self.position_mode = config.position_mode
        #: Set when the venue disagreed with the row, so the pool can write the
        #: correction down and the owner can be told.
        self.position_mode_on_venue: PositionMode | None = None

        self._rest: Any = self._prepare(self._build_client(ccxt_async))
        self._ws: Any = (
            self._prepare(self._build_client(ccxt_pro)) if config.enable_websocket else None
        )

        self.capabilities = self._resolve_capabilities(capability_overrides or {})
        # A venue that cannot hold a stop is refused now, not when a position is
        # already open and unprotected.
        self.capabilities.require_stop(self.code)

        self.resilience = resilience or Resilience(venue=self.code, account_id=self.account_id)
        self._specs: dict[str, SymbolSpec] = {}
        self._markets_loaded = False
        self._settle_asset: str | None = None

    # -- construction ------------------------------------------------------

    def _client_options(self) -> dict[str, Any]:
        """ccxt constructor options. Overridden where a venue needs more."""
        return {
            "apiKey": self.config.api_key,
            "secret": self.config.api_secret,
            **({"password": self.config.password} if self.config.password else {}),
            "enableRateLimit": True,
            "timeout": self.config.timeout_ms,
            "options": {
                "defaultType": "swap",
                "recvWindow": self.config.recv_window_ms,
            },
            **dict(self.config.proxy_kwargs),
        }

    def _build_client(self, module: Any) -> Any:
        # ccxt makes its own aiohttp session, so the default resolver is the
        # only lever. c-ares cannot reach a DNS server from the VPS; the OS
        # resolver on the same box can. See src/runtime/dns.py.
        install_system_resolver()
        exchange_class = getattr(module, self.config.exchange_id, None)
        if exchange_class is None:
            raise NotSupportedError(
                f"ccxt {module.__name__} has no exchange {self.config.exchange_id!r}",
                venue=self.config.exchange_id,
            )
        return exchange_class(self._client_options())

    def _prepare(self, client: Any) -> Any:
        """Post-construction settings that apply to any client.

        Separate from :meth:`_build_client` so that overriding construction --
        which the tests do -- cannot accidentally skip the sandbox switch. On
        BingX that switch is the difference between virtual VST and real money.
        """
        if self.config.demo:
            client.set_sandbox_mode(True)
        return client

    def _resolve_capabilities(self, overrides: Mapping[str, Any]) -> Capabilities:
        ws_describe = self._ws.describe() if self._ws is not None else None
        return from_ccxt(self._rest.describe(), ws_describe).with_overrides(overrides)

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        await self.load_markets()
        await self._adopt_position_mode()

    async def _adopt_position_mode(self) -> None:
        """Ask the venue which mode this account is in, and believe the answer.

        **The account row is a declaration; the venue is the fact.** Hedge and
        one-way need different order shapes and each rejects the other's, so a
        row that disagrees with the venue is not a preference that goes unmet --
        it is every order failing. That is what happened on the client's box:
        `position_mode` defaults to ``oneway``, nobody had reason to change it,
        the BingX account was in hedge mode, and so ccxt sent
        ``positionSide=BOTH`` and BingX answered

            109400  In the Hedge mode, the 'PositionSide' field can only be set
                    to LONG or SHORT

        on every single entry. The bot announced "order registered", the venue
        refused it, and nothing in the system had ever asked the question whose
        answer was one read-only call away.

        ``check_alignment`` in ``runtime/exchanges.py`` has asked it since phase
        2 -- but only from an operator script. Nothing on the path a signal
        actually takes did.

        Adopting rather than refusing, and rather than changing the venue.
        Refusing would leave the owner with a bot that does nothing for a
        setting they cannot see; changing the venue's mode is an edit to
        somebody's exchange account made as a side effect of connecting to it,
        and BingX refuses it outright while a position is open. Shaping the
        order the way the venue expects is the only one of the three that is
        both correct now and safe.

        The disagreement is recorded rather than swallowed: `AdapterPool` writes
        the venue's answer back to the row, so the Mini App stops showing a mode
        the account is not in.
        """
        if not self.capabilities.fetch_position_mode:
            return
        try:
            on_venue = await self.fetch_position_mode()
        except Exception as exc:
            # Not fatal. Without an answer the declared mode is the best guess
            # available, which is exactly where this started -- but a venue that
            # will not answer a read is a venue that is about to fail health.
            log.warning(
                "exchange.position_mode_unreadable",
                venue=self.code,
                account_id=self.account_id,
                error=str(exc),
            )
            return

        if on_venue is self.position_mode:
            self.position_mode_on_venue = None
            return

        log.error(
            "exchange.position_mode_mismatch",
            venue=self.code,
            account_id=self.account_id,
            declared=self.declared_position_mode.value,
            on_venue=on_venue.value,
            detail="shaping orders for the venue's mode; the account row is wrong",
        )
        self.position_mode_on_venue = on_venue
        self.position_mode = on_venue

    async def close(self) -> None:
        """Close both clients, and do not let one failure hide the other."""
        for client in (self._rest, self._ws):
            if client is None:
                continue
            with contextlib.suppress(Exception):
                await client.close()

    async def health_check(self) -> HealthReport:
        """Clock, credentials and settle asset, in one read-only pass.

        Deliberately not just "did a call succeed": a clock outside the recv
        window fails signing with an error that reads like bad credentials, and
        that has cost real debugging time on this venue before.
        """
        try:
            before = time.time() * 1000
            server_time = await self.resilience.read(
                EndpointClass.PUBLIC, self._rest.fetch_time, name="fetch_time"
            )
            after = time.time() * 1000
            skew = float(server_time) - (before + after) / 2

            balance = await self.fetch_balance()
        except ExchangeError as exc:
            return HealthReport(ok=False, detail=str(exc))
        except Exception as exc:  # pragma: no cover - defensive
            return HealthReport(ok=False, detail=f"{type(exc).__name__}: {exc}")

        # Measured against what signing actually tolerates. The venue accepts a
        # request whose timestamp is within ``recvWindow`` of its own clock; a
        # fixed 1 s limit marked the demo account unhealthy for fifteen minutes
        # on 2026-09-15 over a 2.1 s skew -- BingX's demo clock, not ours, which
        # chrony had within a millisecond -- and three signals were refused
        # while every signed request was still succeeding.
        limit = max(MAX_CLOCK_SKEW_MS, self.config.recv_window_ms / 2)
        if abs(skew) > limit:
            return HealthReport(
                ok=False,
                detail=(
                    f"clock skew {skew:.0f}ms exceeds {limit:.0f}ms; "
                    "signed requests will start failing"
                ),
                clock_skew_ms=skew,
                settle_asset=balance.settle_asset,
            )
        detail = f"authenticated; {balance.total} {balance.settle_asset}"
        if self.position_mode_on_venue is not None:
            # Reported on a *healthy* account, deliberately. Orders are being
            # shaped for the venue's real mode, so trading works -- but the row
            # the owner reads in the Mini App says something else, and hedge
            # against one-way is not a cosmetic difference: in one-way a short
            # closes a long. They have to be told, and this is the field the
            # account row already surfaces.
            detail += (
                f"; position mode on the venue is {self.position_mode_on_venue.value}, "
                f"not the {self.declared_position_mode.value} this account is set to"
            )
        return HealthReport(
            ok=True,
            detail=detail,
            clock_skew_ms=skew,
            settle_asset=balance.settle_asset,
        )

    # -- markets -----------------------------------------------------------

    async def load_markets(self, *, reload: bool = False) -> None:
        """Fetch and cache the venue's trading rules for every swap market.

        Failure raises. The reference fabricated a default spec when this call
        failed -- a tick size of 0.0001 for every symbol including BTC -- and
        every number downstream was then silently wrong. Fail closed instead: no
        specs means no trading, which is loud and correct.
        """
        markets = await self.resilience.read(
            EndpointClass.PUBLIC,
            lambda: self._rest.load_markets(reload),
            name="load_markets",
        )
        tick_size_mode = self._rest.precisionMode == ccxt.TICK_SIZE
        fetched_at = datetime.now(tz=UTC)

        self._specs = swap_specs(markets, tick_size_mode=tick_size_mode, at=fetched_at)
        self._markets_loaded = True
        log.info("exchange.markets_loaded", venue=self.code, swap_markets=len(self._specs))

    def spec(self, symbol: str) -> SymbolSpec:
        if not self._markets_loaded:
            raise SymbolNotSupportedError(
                "markets have not been loaded; call start() first", venue=self.code
            )
        spec = self._specs.get(symbol)
        if spec is None:
            raise SymbolNotSupportedError(
                f"{symbol} is not a swap market on this venue", venue=self.code, symbol=symbol
            )
        return spec

    @property
    def symbols(self) -> Sequence[str]:
        return tuple(self._specs)

    def round_price(self, symbol: str, price: Decimal, *, direction: RoundDir) -> Decimal:
        return self.spec(symbol).round_price(price, direction)

    def round_amount(self, symbol: str, amount: Decimal, *, direction: RoundDir) -> Decimal:
        return self.spec(symbol).round_amount(amount, direction)

    def validate_order(self, symbol: str, price: Decimal, amount: Decimal) -> None:
        self.spec(symbol).validate(price, amount)

    async def mark_price(self, symbol: str) -> Decimal:
        """Mark, not last: it is what the venue triggers stops against."""
        ticker = await self.resilience.read(
            EndpointClass.PUBLIC,
            lambda: self._rest.fetch_ticker(symbol),
            name="fetch_ticker",
        )
        for key in ("mark", "markPrice", "last", "close"):
            price = to_decimal((ticker.get("info") or {}).get(key) or ticker.get(key))
            if price and price > ZERO:
                return price
        raise TransientExchangeError(
            f"no usable price for {symbol}", venue=self.code, symbol=symbol
        )

    async def last_price(self, symbol: str) -> Decimal:
        """Last traded, not mark: the number the venue's chart and TradingView show.

        The client compared the price on their open positions with TradingView
        and found it off by a little (2026-09-16). Part of that is the demo
        market, which is a separate order book; the rest was that every screen
        showed the *mark*, which no chart draws.
        """
        ticker = await self.resilience.read(
            EndpointClass.PUBLIC,
            lambda: self._rest.fetch_ticker(symbol),
            name="fetch_ticker",
        )
        for key in ("last", "close", "lastPrice"):
            price = to_decimal(ticker.get(key) or (ticker.get("info") or {}).get(key))
            if price and price > ZERO:
                return price
        raise TransientExchangeError(f"no last price for {symbol}", venue=self.code, symbol=symbol)

    # -- account -----------------------------------------------------------

    async def fetch_balance(self) -> Balance:
        raw = await self.resilience.read(
            EndpointClass.READ, self._rest.fetch_balance, name="fetch_balance"
        )
        return self._to_balance(raw)

    def _to_balance(self, raw: Mapping[str, Any]) -> Balance:
        totals: dict[str, Decimal] = {
            asset: value
            for asset, amount in (raw.get("total") or {}).items()
            if (value := decimal_or_zero(amount)) != ZERO
        }
        asset = self._pick_settle_asset(totals)
        entry = raw.get(asset) or {}
        return Balance(
            settle_asset=asset,
            free=decimal_or_zero(entry.get("free")),
            used=decimal_or_zero(entry.get("used")),
            total=decimal_or_zero(entry.get("total")),
            equity=self._equity_from(raw, asset),
            raw=totals,
        )

    def _pick_settle_asset(self, totals: Mapping[str, Decimal]) -> str:
        """Which asset this account actually settles in.

        Not assumed to be USDT. BingX's demo environment funds accounts in
        **VST**, so code that reads ``balance["USDT"]`` finds nothing, sizes
        every position at zero and places no orders at all -- without raising.
        The largest non-zero balance is the answer, and a remembered
        ``_settle_asset`` keeps it stable once a position has been opened
        against it.
        """
        if self._settle_asset and self._settle_asset in totals:
            return self._settle_asset
        if not totals:
            return self._settle_asset or "USDT"
        asset = max(totals.items(), key=lambda item: item[1])[0]
        self._settle_asset = asset
        return asset

    def _equity_from(self, raw: Mapping[str, Any], asset: str) -> Decimal | None:
        """Balance plus unrealised P&L, which is what sizing must use.

        Generic here and overridden per venue: an open loser reduces what is
        actually risk-able, and sizing off ``total`` would keep betting the same
        stake out of a shrinking account.
        """
        return None

    async def fetch_positions(
        self, symbols: Sequence[str] | None = None, *, fresh: bool = False
    ) -> Sequence[PositionSnapshot]:
        raw = await self.resilience.read(
            EndpointClass.READ,
            lambda: self._rest.fetch_positions(list(symbols) if symbols else None),
            name="fetch_positions",
        )
        return tuple(
            snapshot
            for position in raw
            if (snapshot := self._to_position(position)) is not None and snapshot.is_open
        )

    def _to_position(self, raw: Mapping[str, Any]) -> PositionSnapshot | None:
        symbol = raw.get("symbol")
        contracts = to_decimal(raw.get("contracts"))
        if not symbol or contracts is None:
            return None
        leverage = to_decimal(raw.get("leverage"))
        return PositionSnapshot(
            symbol=str(symbol),
            side=Side.SHORT if str(raw.get("side")).lower() == "short" else Side.LONG,
            contracts=abs(contracts),
            entry_price=to_decimal(raw.get("entryPrice")),
            mark_price=to_decimal(raw.get("markPrice")),
            liquidation_price=to_decimal(raw.get("liquidationPrice")),
            unrealized_pnl=to_decimal(raw.get("unrealizedPnl")),
            leverage=int(leverage) if leverage else None,
            notional=to_decimal(raw.get("notional")),
        )

    async def set_leverage(self, symbol: str, leverage: int) -> None:
        """Apply the leverage, on every side the venue keeps one for.

        **Every side is attempted, even after one fails.** In hedge mode this is
        two calls -- leverage belongs to a position side -- and returning on the
        first failure left the long at the new value and the short at the old
        one. That is exactly the half-applied setting `_leverage_param_sets`'
        docstring warns about, and it only ever becomes visible on the trade
        that loses. The first failure is still what comes out; it is raised
        after the rest have been tried rather than instead of trying them.
        """
        if not self.capabilities.set_leverage:
            raise NotSupportedError("this venue cannot set leverage", venue=self.code)
        first: Exception | None = None
        for params in self._leverage_param_sets():
            try:
                await self._write(
                    lambda p=params: self._rest.set_leverage(leverage, symbol, p),
                    name="set_leverage",
                    tolerate_no_change=True,
                )
            except Exception as exc:
                log.warning(
                    "exchange.set_leverage_failed",
                    venue=self.code,
                    symbol=symbol,
                    side=params.get("side", "-"),
                    error=str(exc),
                )
                first = first or exc
        if first is not None:
            raise first

    def _leverage_param_sets(self) -> tuple[dict[str, Any], ...]:
        """One entry per call the venue needs.

        A tuple rather than a dict because hedge mode is genuinely two calls on
        some venues: leverage is a property of a position side, and setting it
        for the long while leaving the short at its old value is the kind of
        half-applied setting that only shows up on the losing trade.
        """
        return ({},)

    async def set_margin_mode(self, symbol: str, mode: MarginMode) -> None:
        if not self.capabilities.set_margin_mode:
            raise NotSupportedError("this venue cannot set margin mode", venue=self.code)
        await self._write(
            lambda: self._rest.set_margin_mode(mode.value, symbol),
            name="set_margin_mode",
            tolerate_no_change=True,
        )

    async def fetch_position_mode(self) -> PositionMode:
        """Ask the venue which mode this account is in.

        Worth a round trip at startup. Both modes are supported, but an order
        shaped for one is rejected by the other, and BingX's way of saying so
        names a ``PositionSide`` field that no call site here ever sets. Read
        once, a mismatch is one clear sentence; unread, it is an error message
        that points at the wrong thing.
        """
        if not self.capabilities.fetch_position_mode:
            raise NotSupportedError("this venue will not report its position mode", venue=self.code)
        answer = await self._read(
            EndpointClass.READ, self._rest.fetch_position_mode, name="fetch_position_mode"
        )
        return PositionMode.HEDGE if answer.get("hedged") else PositionMode.ONEWAY

    async def set_position_mode(self, *, hedge: bool) -> None:
        if not self.capabilities.set_position_mode:
            raise NotSupportedError("this venue cannot set position mode", venue=self.code)
        await self._write(
            lambda: self._rest.set_position_mode(hedge),
            name="set_position_mode",
            tolerate_no_change=True,
        )

    # -- placing orders ----------------------------------------------------

    async def place_entry(self, request: EntryRequest) -> OrderAck:
        """Open or add to a position, carrying the stop where the venue allows.

        The stop is attached to *this* request rather than placed after the fill
        is observed. That is the difference between a naked window of zero and a
        naked window of however long it takes to notice -- which in the reference
        was seconds at best and a restart at worst.
        """
        self.spec(request.symbol)  # fail fast on an unknown market
        if request.stop_loss is not None and not self.capabilities.stop_on_entry:
            raise NotSupportedError(
                "this venue cannot attach a stop to an entry order; "
                "place the bracket separately and accept the naked window",
                venue=self.code,
            )

        order_type, params = self._entry_type_and_params(request)
        price = float(request.price) if request.price is not None else None

        raw = await self._create_order(
            symbol=request.symbol,
            order_type=order_type,
            side=request.side,
            amount=request.amount,
            price=price,
            params=params,
            name="place_entry",
        )
        return self._to_ack(
            raw,
            client_order_id=request.client_order_id,
            symbol=request.symbol,
            purpose=OrderPurpose.ENTRY,
            stop_attached=request.stop_loss is not None,
        )

    def _entry_type_and_params(self, request: EntryRequest) -> tuple[str, dict[str, Any]]:
        params: dict[str, Any] = {"clientOrderId": request.client_order_id, **self._mode_params()}
        if request.post_only:
            params["postOnly"] = True

        if request.order_type in (OrderType.STOP_MARKET, OrderType.STOP_LIMIT):
            # A "buy at 45000 while price is 44000" is not a limit order: as a
            # limit it fills immediately at a better-looking price the signal did
            # not ask for. It is a stop-entry, and the venue holds the trigger.
            params["triggerPrice"] = float(request.trigger_price or ZERO)

        if request.stop_loss is not None:
            params["stopLoss"] = self._attached_stop(request.stop_loss, request.amount)
        if request.take_profit is not None:
            params["takeProfit"] = self._attached_stop(request.take_profit, request.amount)

        ccxt_type = (
            "limit" if request.order_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) else "market"
        )
        return ccxt_type, params

    def _attached_stop(self, stop: StopSpec, amount: Decimal) -> dict[str, Any]:
        """ccxt's unified shape for a protective order riding on another one."""
        attached: dict[str, Any] = {
            "triggerPrice": float(stop.trigger_price),
            "quantity": float(amount),
            **self._trigger_params(stop.trigger_by),
        }
        if stop.limit_price is not None:
            attached["price"] = float(stop.limit_price)
        return attached

    def _trigger_params(self, trigger_by: TriggerBy) -> dict[str, Any]:
        """Which price the venue watches. Overridden where it is configurable."""
        return {}

    def _mode_params(self) -> dict[str, Any]:
        """Tell ccxt which position mode this account is in.

        ccxt derives the venue's ``positionSide`` from this together with the
        order side and whether the order is reduce-only, which is the whole
        reason the flag is passed rather than the field being set here: the
        mapping differs per venue and getting it wrong is a rejected order, not
        a wrong position.
        """
        return {"hedged": True} if self.position_mode is PositionMode.HEDGE else {}

    async def place_bracket(self, request: BracketRequest) -> BracketAck:
        """Place the protective orders, **stop first**.

        Sequential rather than batched, even where the venue supports batching.
        A batch that raises after partially succeeding leaves us unable to say
        which legs are live, and re-placing them would double the ladder --
        which is a worse failure than three round trips instead of one. The
        batching capability is recorded and stays unused until those semantics
        are pinned down against the demo environment.

        Stop first because it is the leg whose absence is an emergency; a
        take-profit that fails is a disappointment.
        """
        targets = tuple(leg for leg in request.legs if leg.purpose is not OrderPurpose.SL)
        ordered = (*request.stop_legs, *targets)
        placed: list[OrderAck] = []
        failed: list[LegFailure] = []
        unknown: list[LegFailure] = []

        for leg in ordered:
            try:
                placed.append(await self.place_protective(leg))
            except AmbiguousResultError as exc:
                # Unknown, not failed: reporting it as failed would invite a
                # retry that could double the leg.
                #
                # **Reported rather than raised.** This used to `raise`, which
                # threw away `placed` -- and since the stop goes first, `placed`
                # is exactly where the confirmed stop was. The caller marked the
                # whole bracket UNKNOWN, so a live stop read as in doubt and the
                # next sync placed a second one. Stopping here also leaves the
                # remaining legs unsent, which the caller records as
                # `not_placed`: not sent is not the same as in doubt.
                unknown.append(
                    LegFailure(
                        client_order_id=leg.client_order_id,
                        purpose=leg.purpose,
                        reason=str(exc),
                    )
                )
                log.error(
                    "exchange.bracket_leg_ambiguous",
                    venue=self.code,
                    account_id=self.account_id,
                    symbol=leg.symbol,
                    purpose=leg.purpose.value,
                    client_order_id=leg.client_order_id,
                    error=str(exc),
                )
                break
            except ExchangeError as exc:
                log.warning(
                    "exchange.bracket_leg_failed",
                    venue=self.code,
                    account_id=self.account_id,
                    symbol=leg.symbol,
                    purpose=leg.purpose.value,
                    client_order_id=leg.client_order_id,
                    error=str(exc),
                )
                failed.append(
                    LegFailure(
                        client_order_id=leg.client_order_id,
                        purpose=leg.purpose,
                        reason=str(exc),
                        position_gone=isinstance(exc, PositionGoneError),
                    )
                )

        return BracketAck(placed=tuple(placed), failed=tuple(failed), unknown=tuple(unknown))

    async def place_protective(self, request: ProtectiveRequest) -> OrderAck:
        """One reduce-only take-profit or stop against an existing position."""
        params: dict[str, Any] = {
            "clientOrderId": request.client_order_id,
            "reduceOnly": True,
            **self._trigger_params(request.trigger_by),
            **self._mode_params(),
        }
        key = "stopLossPrice" if request.purpose is OrderPurpose.SL else "takeProfitPrice"
        params[key] = float(request.trigger_price)

        raw = await self._create_order(
            symbol=request.symbol,
            order_type="limit" if request.limit_price is not None else "market",
            side=request.side,
            amount=request.amount,
            price=float(request.limit_price) if request.limit_price is not None else None,
            params=params,
            name=f"place_{request.purpose.value}",
        )
        return self._to_ack(
            raw,
            client_order_id=request.client_order_id,
            symbol=request.symbol,
            purpose=request.purpose,
        )

    async def amend_stop(self, request: AmendStopRequest) -> OrderAck:
        """Move a stop by placing the replacement **before** retiring the old one.

        For a moment the position carries two stops. Both are reduce-only, so the
        second is a no-op once the first has closed the position -- harmless.
        Cancelling first would leave the position unprotected for the duration of
        a round trip, which is not.
        """
        ack = await self.place_protective(request.replacement)

        if request.previous_client_order_id or request.previous_exchange_order_id:
            try:
                await self.cancel_order(
                    request.replacement.symbol,
                    client_order_id=request.previous_client_order_id or "",
                    exchange_order_id=request.previous_exchange_order_id,
                )
            except ExchangeError as exc:
                # The position is over-protected, not under-protected. Log it and
                # let the reconciler retire the orphan.
                log.warning(
                    "exchange.stale_stop_not_cancelled",
                    venue=self.code,
                    account_id=self.account_id,
                    symbol=request.replacement.symbol,
                    client_order_id=request.previous_client_order_id,
                    error=str(exc),
                )
        return ack

    async def amend_protection(
        self,
        symbol: str,
        side: Side,
        *,
        stop_loss: Decimal | None,
        take_profit: Decimal | None,
    ) -> None:
        # A crypto venue holds each stop and target as its own order; the
        # bracket converges them through place_bracket/amend_stop.
        raise NotSupportedError(
            "this venue holds its protection as separate orders", venue=self.code
        )

    async def close_position(
        self,
        symbol: str,
        side: Side,
        *,
        client_order_id: str,
        amount: Decimal | None = None,
    ) -> OrderAck:
        """Reduce-only market close. ``amount=None`` closes whatever is open."""
        if amount is None:
            positions = await self.fetch_positions([symbol])
            open_position = next((p for p in positions if p.side is side), None)
            if open_position is None:
                raise OrderNotFoundError(
                    f"no open {side.value} position on {symbol}", venue=self.code, symbol=symbol
                )
            amount = open_position.contracts

        closing_side = OrderSide.SELL if side is Side.LONG else OrderSide.BUY
        raw = await self._create_order(
            symbol=symbol,
            order_type="market",
            side=closing_side,
            amount=amount,
            price=None,
            params={
                "clientOrderId": client_order_id,
                "reduceOnly": True,
                **self._mode_params(),
            },
            name="close_position",
        )
        return self._to_ack(
            raw, client_order_id=client_order_id, symbol=symbol, purpose=OrderPurpose.CLOSE
        )

    async def _create_order(
        self,
        *,
        symbol: str,
        order_type: str,
        side: OrderSide,
        amount: Decimal,
        price: float | None,
        params: dict[str, Any],
        name: str,
    ) -> Mapping[str, Any]:
        """The single choke point every order passes through.

        One place converts, one place normalises errors as *mutating*, one place
        runs the call exactly once. Anything that bypasses it would also bypass
        all three.
        """

        try:
            result = await self._write(
                lambda: self._rest.create_order(
                    symbol, order_type, side.value, float(amount), price, params
                ),
                name=name,
            )
        except Exception as exc:
            await self._reread_position_mode_if_that_was_it(exc)
            raise
        return result if isinstance(result, Mapping) else {}

    async def _reread_position_mode_if_that_was_it(self, exc: BaseException) -> None:
        """The venue said the position side was wrong. Go and ask it again.

        The mode is read once, at `start()`. That is right for a setting nobody
        changes -- and it is changed, from the venue's own app, by an owner who
        has no reason to think a bot cares. From that moment every order is
        shaped for the wrong mode and the process has no way to find out until
        it restarts.

        **It does not retry the order**, and that is deliberate rather than
        lazy. A `create_order` that failed may still have reached the matching
        engine, and re-sending it is how one signal becomes two positions --
        the rule this whole adapter is built around. So the mode is corrected
        and the original error is re-raised: this signal is lost, and the next
        one works. One signal is the whole price of self-healing here.
        """
        if not self.capabilities.fetch_position_mode:
            return
        message = str(exc).lower()
        if "positionside" not in message.replace(" ", "").replace("'", ""):
            return
        try:
            on_venue = await self.fetch_position_mode()
        except Exception as read_error:  # pragma: no cover - defensive
            log.warning("exchange.position_mode_recheck_failed", error=str(read_error))
            return
        if on_venue is self.position_mode:
            # The mode is right and the complaint is about something else in the
            # request. Saying so beats silently re-reading forever.
            log.error(
                "exchange.position_side_rejected",
                venue=self.code,
                account_id=self.account_id,
                mode=self.position_mode.value,
                detail="the venue rejected the position side while the mode agrees",
            )
            return
        log.error(
            "exchange.position_mode_changed_under_us",
            venue=self.code,
            account_id=self.account_id,
            was=self.position_mode.value,
            now=on_venue.value,
            detail="orders are reshaped from the next one; this one is not retried",
        )
        self.position_mode_on_venue = on_venue
        self.position_mode = on_venue

    async def _write(
        self,
        call: Any,
        *,
        name: str,
        tolerate_no_change: bool = False,
        tolerate_missing: bool = False,
    ) -> Any:
        """Run a state-changing call once, normalising its errors as *mutating*.

        Normalisation happens **inside** the call rather than around it, so the
        circuit breaker sees this project's error types and can tell a transport
        failure from a rejected order. Wrapping it on the outside would hand the
        breaker a raw ccxt exception, which it would not count -- and a venue
        that had stopped answering would never trip it.
        """

        async def wrapped() -> Any:
            try:
                return await call()
            except ccxt.NoChange as exc:
                # Setting a thing to what it already is has succeeded, whatever
                # the venue chooses to call it.
                if tolerate_no_change:
                    return None
                raise normalize_error(exc, venue=self.code, mutating=True) from exc
            except Exception as exc:
                # Cancellation is idempotent by intent: the caller wants the
                # order not to exist, and it does not.
                if tolerate_missing and self._is_missing_order(exc):
                    return None
                raise normalize_error(exc, venue=self.code, mutating=True) from exc

        return await self.resilience.write(wrapped, name=name)

    def _to_ack(
        self,
        raw: Mapping[str, Any],
        *,
        client_order_id: str,
        symbol: str,
        purpose: OrderPurpose,
        stop_attached: bool = False,
    ) -> OrderAck:
        amount = decimal_or_zero(raw.get("amount"))
        filled = decimal_or_zero(raw.get("filled"))
        exchange_order_id = raw.get("id")

        # No status in the response is not an error: the venue accepted the order
        # and simply did not say more. SUBMITTED is the honest reading, and the
        # reconciler settles it from there.
        status = (
            to_order_status(raw.get("status"), filled=filled, amount=amount)
            if raw.get("status")
            else OrderStatus.SUBMITTED
        )
        return OrderAck(
            client_order_id=client_order_id,
            exchange_order_id=str(exchange_order_id) if exchange_order_id else None,
            symbol=symbol,
            status=status,
            purpose=purpose,
            filled=filled,
            average=to_decimal(raw.get("average")),
            stop_attached=stop_attached,
            submitted_at=to_datetime(raw.get("timestamp")) or datetime.now(tz=UTC),
            raw=dict(raw.get("info") or {}),
        )

    # -- cancelling --------------------------------------------------------

    async def cancel_order(
        self,
        symbol: str,
        *,
        client_order_id: str,
        exchange_order_id: str | None = None,
    ) -> None:
        """Cancel one order. An order that is already gone is a success.

        Cancellation is idempotent by intent: the caller wants the order not to
        exist, and it does not. Raising here would make every reconciler pass
        noisy for no benefit.
        """
        params: dict[str, Any] = {}
        order_id = exchange_order_id
        if order_id is None:
            if not client_order_id:
                raise InvalidOrderError("cancel needs an order id", venue=self.code)
            params["clientOrderId"] = client_order_id
            order_id = client_order_id

        await self._write(
            lambda: self._rest.cancel_order(order_id, symbol, params),
            name="cancel_order",
            tolerate_missing=True,
        )

    def _is_missing_order(self, exc: BaseException) -> bool:
        """Does this error mean the order is simply not there any more?

        ccxt's exception map is per venue and incomplete, so a venue that
        answers "order not exist" with its own error code arrives here as a
        generic ``ExchangeError`` rather than ``OrderNotFound``. Overridden
        where that is true. Getting it wrong makes cancellation stop being
        idempotent -- every reconciler pass raises over an order that is already
        gone, which is exactly the noise the tolerance exists to remove.
        """
        return isinstance(exc, ccxt.OrderNotFound)

    async def cancel_all(self, symbol: str) -> None:
        if not self.capabilities.cancel_all:
            for order in await self.fetch_open_orders(symbol):
                await self.cancel_order(
                    symbol,
                    client_order_id=order.client_order_id or "",
                    exchange_order_id=order.exchange_order_id,
                )
            return

        await self._write(
            lambda: self._rest.cancel_all_orders(symbol),
            name="cancel_all_orders",
            tolerate_missing=True,
        )

    # -- reading orders ----------------------------------------------------

    async def fetch_order(
        self,
        symbol: str,
        *,
        client_order_id: str,
        exchange_order_id: str | None = None,
    ) -> OrderSnapshot:
        if exchange_order_id is None:
            found = await self.find_order_by_client_id(symbol, client_order_id)
            if found is None:
                raise OrderNotFoundError(
                    f"no order {client_order_id!r} on {symbol}",
                    venue=self.code,
                    symbol=symbol,
                )
            return found

        raw = await self._read(
            EndpointClass.READ,
            lambda: self._rest.fetch_order(exchange_order_id, symbol),
            name="fetch_order",
        )
        return self._to_order(raw)

    async def find_order_by_client_id(
        self, symbol: str, client_order_id: str
    ) -> OrderSnapshot | None:
        """Resolve an order by *our* id -- the ambiguous-timeout recovery path.

        Where the venue supports the lookup this is one call. Where it does not
        -- BingX, on ccxt 4.5.64 -- it sweeps the open, closed and cancelled
        lists instead. That is several round trips, which is why the port keeps
        it separate from :meth:`fetch_order`: it answers a question asked once
        per unknown order, never on a timer.

        ``None`` means the venue has no such order, which after a timeout is the
        answer that matters: nothing was placed.
        """
        if self.capabilities.fetch_order_by_client_id:
            try:
                raw = await self._read(
                    EndpointClass.READ,
                    lambda: self._rest.fetch_order(
                        client_order_id, symbol, {"clientOrderId": client_order_id}
                    ),
                    name="fetch_order_by_client_id",
                )
            except OrderNotFoundError:
                return None
            return self._to_order(raw)

        for fetch, name in self._order_sweep(symbol):
            try:
                orders = await self._read(EndpointClass.READ, fetch, name=name)
            except (NotSupportedError, OrderNotFoundError):
                continue
            for raw in orders:
                if raw.get("clientOrderId") == client_order_id:
                    return self._to_order(raw)
        return None

    def _order_sweep(self, symbol: str) -> Sequence[tuple[Any, str]]:
        """Where to look, cheapest and most likely first."""
        sweep: list[tuple[Any, str]] = [
            (lambda: self._rest.fetch_open_orders(symbol), "fetch_open_orders")
        ]
        if self._rest.has.get("fetchClosedOrders"):
            sweep.append((lambda: self._rest.fetch_closed_orders(symbol), "fetch_closed_orders"))
        if self._rest.has.get("fetchCanceledOrders"):
            sweep.append(
                (lambda: self._rest.fetch_canceled_orders(symbol), "fetch_canceled_orders")
            )
        return sweep

    async def fetch_open_orders(self, symbol: str | None = None) -> Sequence[OrderSnapshot]:
        raw = await self._read(
            EndpointClass.READ,
            lambda: self._rest.fetch_open_orders(symbol),
            name="fetch_open_orders",
        )
        return tuple(self._to_order(order) for order in raw)

    async def fetch_my_trades(
        self, symbol: str | None = None, since: datetime | None = None
    ) -> Sequence[FillSnapshot]:
        since_ms = int(since.timestamp() * 1000) if since else None
        params = self._my_trades_params()
        raw = await self._read(
            EndpointClass.READ,
            lambda: self._rest.fetch_my_trades(symbol, since_ms, None, params),
            name="fetch_my_trades",
        )
        return tuple(fill for trade in raw if (fill := self._to_fill(trade)) is not None)

    async def _read(self, endpoint: EndpointClass, call: Any, *, name: str) -> Any:
        """Run a read and normalise its errors as non-mutating."""

        async def wrapped() -> Any:
            try:
                return await call()
            except Exception as exc:
                raise normalize_error(exc, venue=self.code, mutating=False) from exc

        return await self.resilience.read(endpoint, wrapped, name=name)

    def _to_order(self, raw: Mapping[str, Any]) -> OrderSnapshot:
        amount = decimal_or_zero(raw.get("amount"))
        filled = decimal_or_zero(raw.get("filled"))
        fee = raw.get("fee") or {}
        client_order_id = raw.get("clientOrderId")
        exchange_order_id = raw.get("id")
        return OrderSnapshot(
            client_order_id=str(client_order_id) if client_order_id else None,
            exchange_order_id=str(exchange_order_id) if exchange_order_id else None,
            symbol=str(raw.get("symbol") or ""),
            status=to_order_status(raw.get("status"), filled=filled, amount=amount),
            side=OrderSide.SELL if str(raw.get("side")).lower() == "sell" else OrderSide.BUY,
            order_type=self._to_order_type(raw),
            amount=amount,
            filled=filled,
            price=to_decimal(raw.get("price")),
            trigger_price=to_decimal(
                raw.get("triggerPrice") or raw.get("stopLossPrice") or raw.get("takeProfitPrice")
            ),
            average=to_decimal(raw.get("average")),
            reduce_only=bool(raw.get("reduceOnly")),
            fee=to_decimal(fee.get("cost")),
            fee_currency=fee.get("currency"),
            timestamp=to_datetime(raw.get("timestamp")),
            raw=dict(raw.get("info") or {}),
        )

    @staticmethod
    def _to_order_type(raw: Mapping[str, Any]) -> OrderType:
        """Reconstruct our order type from ccxt's fields.

        ccxt reports 'market' or 'limit' plus a separate trigger field, so the
        stop-ness of an order lives in ``stopLossPrice`` rather than in ``type``.
        """
        is_limit = str(raw.get("type") or "").lower().endswith("limit")
        if raw.get("stopLossPrice") or (raw.get("triggerPrice") and raw.get("reduceOnly")):
            return OrderType.STOP_LIMIT if is_limit else OrderType.STOP_MARKET
        if raw.get("takeProfitPrice"):
            return OrderType.TAKE_PROFIT_LIMIT if is_limit else OrderType.TAKE_PROFIT_MARKET
        if raw.get("triggerPrice"):
            return OrderType.STOP_LIMIT if is_limit else OrderType.STOP_MARKET
        return OrderType.LIMIT if is_limit else OrderType.MARKET

    def _my_trades_params(self) -> dict[str, Any]:
        """Venue-specific parameters for ``fetch_my_trades``. None by default."""
        return {}

    def _to_fill(self, raw: Mapping[str, Any]) -> FillSnapshot | None:
        trade_id = raw.get("id")
        price = to_decimal(raw.get("price"))
        amount = to_decimal(raw.get("amount"))
        if not trade_id or price is None or amount is None:
            return None
        fee = raw.get("fee") or {}
        order_id = raw.get("order")
        info = raw.get("info") or {}
        return FillSnapshot(
            exchange_trade_id=str(trade_id),
            exchange_order_id=str(order_id) if order_id else None,
            client_order_id=raw.get("clientOrderId"),
            symbol=str(raw.get("symbol") or ""),
            side=OrderSide.SELL if str(raw.get("side")).lower() == "sell" else OrderSide.BUY,
            price=price,
            amount=amount,
            fee=to_decimal(fee.get("cost")),
            fee_currency=fee.get("currency"),
            is_maker=(raw.get("takerOrMaker") == "maker") if raw.get("takerOrMaker") else None,
            # Trusted over anything we compute: the venue is the one holding the
            # money, and its number is the one the balance moved by.
            realized_pnl=to_decimal(
                info.get("realizedPnl") or info.get("realisedPnl") or info.get("profit")
            ),
            timestamp=to_datetime(raw.get("timestamp")),
        )

    # -- streams -----------------------------------------------------------

    async def _watch(self, method: str, capability: bool, name: str) -> AsyncIterator[Any]:
        """Drive one ccxt.pro subscription, reconnecting on transport failures.

        ccxt.pro's ``watch_*`` returns once per batch and has to be called again;
        a disconnect surfaces as an exception from that call. So the loop *is*
        the subscription, and reconnecting means calling it again after a pause
        rather than tearing anything down.
        """
        if self._ws is None or not capability:
            raise NotSupportedError(f"{name} is not available on this venue", venue=self.code)

        backoff = 1.0
        while True:
            try:
                batch = await getattr(self._ws, method)()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error = normalize_error(exc, venue=self.code, mutating=False)
                log.warning(
                    "exchange.stream_reconnect",
                    venue=self.code,
                    account_id=self.account_id,
                    stream=name,
                    delay_s=backoff,
                    error=str(error),
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue

            backoff = 1.0
            yield batch

    async def stream_orders(self) -> AsyncIterator[OrderSnapshot]:
        async for batch in self._watch("watch_orders", self.capabilities.watch_orders, "orders"):
            for raw in batch:
                yield self._to_order(raw)

    async def stream_fills(self) -> AsyncIterator[FillSnapshot]:
        async for batch in self._watch(
            "watch_my_trades", self.capabilities.watch_my_trades, "fills"
        ):
            for raw in batch:
                fill = self._to_fill(raw)
                if fill is not None:
                    yield fill

    async def stream_positions(self) -> AsyncIterator[PositionSnapshot]:
        async for batch in self._watch(
            "watch_positions", self.capabilities.watch_positions, "positions"
        ):
            for raw in batch:
                position = self._to_position(raw)
                if position is not None:
                    yield position

    async def stream_balance(self) -> AsyncIterator[Balance]:
        async for raw in self._watch("watch_balance", self.capabilities.watch_balance, "balance"):
            yield self._to_balance(raw)
