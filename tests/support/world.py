"""The rows a signal needs before it can become a trade.

Shared by every execution test. Kept as a class rather than a pile of fixtures
because the tests do not want the rows so much as they want to *say* things --
"a long on BTC with these targets" -- and each one needs several signals with
different shapes.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from src.db.models.account import ExchangeAccount
from src.db.models.channel import Channel
from src.db.models.message import RawMessage
from src.db.models.owner import Owner
from src.db.models.risk_profile import RiskProfile
from src.db.models.signal import ParsedSignal, SignalTarget
from src.domain.enums import ChannelMode, RawMessageStatus, Side, SignalType, TargetKind
from src.exchanges.models import SymbolSpec
from src.trading.routing import ResolvedRoute

SYMBOL = "BTC/USDT:USDT"
MARK = Decimal(72_000)

#: The real BingX BTC rules, so the tests round exactly as production does.
BTC = SymbolSpec(
    symbol=SYMBOL,
    exchange_symbol="BTC-USDT",
    base="BTC",
    quote="USDT",
    settle="USDT",
    tick_size=Decimal("0.1"),
    step_size=Decimal("0.0001"),
    min_qty=Decimal("0.0001"),
    min_notional=Decimal("2"),
    max_leverage=125,
)


class World:
    """One owner, one account, one profile, one channel -- and signals on demand."""

    def __init__(
        self,
        *,
        owner: Owner,
        account: ExchangeAccount,
        profile: RiskProfile,
        channel: Channel,
        session: AsyncSession,
    ) -> None:
        self.owner = owner
        self.account = account
        self.profile = profile
        self.channel = channel
        self.session = session
        self._seq = 0

    @property
    def route(self) -> ResolvedRoute:
        """Where this channel's signals go, as the settings chain would resolve it."""
        return ResolvedRoute(
            channel_id=self.channel.id,
            mode=ChannelMode.MONITORING,
            exchange_account_id=self.account.id,
            size_multiplier=Decimal(1),
            invert_side=False,
            risk_profile_id=self.profile.id,
            allow_parallel_same_symbol=False,
        )

    async def signal(
        self,
        *,
        side: Side = Side.LONG,
        entries: list[str] | None = None,
        stop: str = "70000",
        tps: list[str] | None = None,
        symbol: str = SYMBOL,
    ) -> ParsedSignal:
        """A parsed signal with its raw message and its targets, ready to execute."""
        self._seq += 1
        raw = RawMessage(
            owner_id=self.owner.id,
            channel_id=self.channel.id,
            tg_chat_id=self.channel.tg_chat_id,
            tg_message_id=1000 + self._seq,
            text_body="long btc",
            status=RawMessageStatus.PARSED,
            received_at=dt.datetime.now(dt.UTC),
        )
        self.session.add(raw)
        await self.session.flush()

        parsed = ParsedSignal(
            owner_id=self.owner.id,
            raw_message_id=raw.id,
            signal_type=SignalType.OPEN,
            symbol_raw="BTC",
            symbol_canonical=symbol,
            side=side,
            stop_loss=Decimal(stop),
            confidence=Decimal(1),
        )
        self.session.add(parsed)
        await self.session.flush()

        rows: list[SignalTarget] = [
            SignalTarget(
                parsed_signal_id=parsed.id,
                kind=TargetKind.ENTRY,
                seq=index,
                price=Decimal(price),
            )
            for index, price in enumerate(entries or ["72000"], start=1)
        ]
        rows += [
            SignalTarget(
                parsed_signal_id=parsed.id, kind=TargetKind.TP, seq=index, price=Decimal(price)
            )
            for index, price in enumerate(tps or ["74000", "76000", "78000"], start=1)
        ]
        self.session.add_all(rows)
        await self.session.flush()
        return parsed


__all__ = ["BTC", "MARK", "SYMBOL", "World"]
