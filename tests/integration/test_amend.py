"""A channel edits a signal that already traded.

Found on the client's account, 2026-09-14/15: every edit of a signal post was
parsed as a new signal and refused as "a position is already open on this
symbol and side" -- the corrected stop (UB 0.128 -> 0.130) and the stop that
had been missing (BTW, added by an edit two minutes later) reached nothing.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest

from src.db.models.message import RawMessage
from src.db.models.signal import ParsedSignal, SignalTarget
from src.domain.enums import (
    EntryOrderType,
    NotificationKind,
    RawMessageStatus,
    SignalType,
    TargetKind,
    TradeStatus,
)
from src.trading.bracket import BracketManager
from src.trading.executor import Executor
from tests.support.world import SYMBOL, World


@pytest.fixture
def closer(uow_factory, pool, brackets, locks):
    from src.trading.closer import Closer

    return Closer(uow_factory, pool, brackets, locks=locks)


@pytest.fixture
def amending(uow_factory, pool, locks, closer, brackets) -> Executor:
    from src.trading.amend import SignalAmender

    return Executor(
        uow_factory, pool, locks=locks, amender=SignalAmender(uow_factory, closer, brackets)
    )


async def edit_of(
    world: World,
    original: ParsedSignal,
    *,
    stop: str,
    tps: list[str],
    entries: list[str] | None = None,
) -> ParsedSignal:
    """A second revision of the same Telegram message, parsed."""
    first = await world.session.get(RawMessage, original.raw_message_id)
    assert first is not None
    raw = RawMessage(
        owner_id=world.owner.id,
        channel_id=world.channel.id,
        tg_chat_id=first.tg_chat_id,
        tg_message_id=first.tg_message_id,
        edit_revision=1,
        text_body="long btc (edited)",
        status=RawMessageStatus.PARSED,
        received_at=dt.datetime.now(dt.UTC),
    )
    world.session.add(raw)
    await world.session.flush()
    parsed = ParsedSignal(
        owner_id=world.owner.id,
        raw_message_id=raw.id,
        signal_type=SignalType.OPEN,
        symbol_raw="BTC",
        symbol_canonical=SYMBOL,
        side=original.side,
        stop_loss=Decimal(stop),
        confidence=Decimal(1),
    )
    world.session.add(parsed)
    await world.session.flush()
    rows = [
        SignalTarget(parsed_signal_id=parsed.id, kind=TargetKind.ENTRY, seq=i, price=Decimal(p))
        for i, p in enumerate(entries or ["72000"], start=1)
    ]
    rows += [
        SignalTarget(parsed_signal_id=parsed.id, kind=TargetKind.TP, seq=i, price=Decimal(p))
        for i, p in enumerate(tps, start=1)
    ]
    world.session.add_all(rows)
    await world.session.flush()
    return parsed


async def trades_of(uow_factory, *signal_ids: int):
    async with uow_factory.read_only() as uow:
        return [
            (int(t.id), t.status, t.sl_price, t.parsed_signal_id)
            for t in await uow.trades.for_signals(list(signal_ids))
        ]


class TestAnOpenPosition:
    async def test_a_tighter_stop_moves_the_stop_and_opens_nothing(
        self, world: World, amending: Executor, brackets: BracketManager, uow_factory
    ) -> None:
        original = await world.signal(stop="70000")
        opened = (await amending.execute_signal(original.id))[0]
        assert opened.trade_id is not None
        await brackets.sync(opened.trade_id)

        edited = await edit_of(world, original, stop="70500", tps=["74000", "76000", "78000"])
        outcomes = await amending.execute_signal(edited.id)

        assert outcomes == []
        rows = await trades_of(uow_factory, original.id, edited.id)
        assert len(rows) == 1
        assert rows[0][2] == Decimal("70500")
        async with uow_factory.read_only() as uow:
            revision = await uow.signals.get(edited.id)
            assert revision is not None
            assert revision.route_denial_code == "edit_applied"
            kinds = [row.kind for row in await uow.outbox.claim_due(limit=50)]
        assert NotificationKind.SIGNAL_AMENDED in kinds
        assert NotificationKind.SIGNAL_DENIED not in kinds

    async def test_a_wider_stop_is_not_applied(
        self, world: World, amending: Executor, brackets: BracketManager, uow_factory
    ) -> None:
        original = await world.signal(stop="70000")
        opened = (await amending.execute_signal(original.id))[0]
        assert opened.trade_id is not None
        await brackets.sync(opened.trade_id)

        edited = await edit_of(world, original, stop="69000", tps=["74000", "76000", "78000"])
        assert await amending.execute_signal(edited.id) == []

        rows = await trades_of(uow_factory, original.id, edited.id)
        assert [row[2] for row in rows] == [Decimal("70000")]
        async with uow_factory.read_only() as uow:
            revision = await uow.signals.get(edited.id)
            assert revision is not None and revision.route_denial_code == "edit_ignored"

    async def test_new_target_prices_move_the_ladder(
        self, world: World, amending: Executor, brackets: BracketManager, uow_factory
    ) -> None:
        original = await world.signal()
        opened = (await amending.execute_signal(original.id))[0]
        assert opened.trade_id is not None
        await brackets.sync(opened.trade_id)

        edited = await edit_of(world, original, stop="70000", tps=["74500", "76500", "78500"])
        assert await amending.execute_signal(edited.id) == []

        async with uow_factory.read_only() as uow:
            legs = sorted(
                (leg.leg_index, leg.target_price)
                for leg in await uow.trades.legs(opened.trade_id)
                if leg.kind.value == "tp"
            )
        assert [price for _, price in legs] == [
            Decimal("74500"),
            Decimal("76500"),
            Decimal("78500"),
        ]


class TestARestingEntry:
    async def test_it_is_withdrawn_and_the_edit_is_planned_instead(
        self, world: World, amending: Executor, uow_factory
    ) -> None:
        world.profile.order_type = EntryOrderType.LIMIT
        await world.session.flush()
        original = await world.signal(entries=["60000"], stop="55000", tps=["65000"])
        first = (await amending.execute_signal(original.id))[0]
        assert first.trade_id is not None

        edited = await edit_of(world, original, entries=["61000"], stop="56000", tps=["66000"])
        outcomes = await amending.execute_signal(edited.id)

        assert len(outcomes) == 1 and outcomes[0].trade_id is not None
        rows = {row[0]: row for row in await trades_of(uow_factory, original.id, edited.id)}
        assert rows[first.trade_id][1] is TradeStatus.CANCELLED
        assert rows[outcomes[0].trade_id][3] == edited.id


class TestNothingToAmend:
    async def test_a_finished_trade_is_left_alone(
        self, world: World, amending: Executor, closer, brackets: BracketManager, uow_factory
    ) -> None:
        original = await world.signal()
        opened = (await amending.execute_signal(original.id))[0]
        assert opened.trade_id is not None
        await brackets.sync(opened.trade_id)
        await closer.close(opened.trade_id)

        edited = await edit_of(world, original, stop="70500", tps=["74000"])
        assert await amending.execute_signal(edited.id) == []
        assert len(await trades_of(uow_factory, original.id, edited.id)) == 1

    async def test_an_edit_of_a_refused_signal_is_a_new_chance(
        self, world: World, amending: Executor, uow_factory
    ) -> None:
        # Refused: stop on the wrong side of the entry for a long.
        original = await world.signal(stop="73000")
        refused = (await amending.execute_signal(original.id))[0]
        assert refused.status is TradeStatus.DENIED

        edited = await edit_of(world, original, stop="70000", tps=["74000", "76000", "78000"])
        outcomes = await amending.execute_signal(edited.id)

        assert len(outcomes) == 1
        assert outcomes[0].status is not TradeStatus.DENIED

    async def test_the_poll_does_not_offer_a_settled_edit_again(
        self, world: World, amending: Executor, brackets: BracketManager, uow_factory
    ) -> None:
        original = await world.signal(stop="70000")
        opened = (await amending.execute_signal(original.id))[0]
        assert opened.trade_id is not None
        await brackets.sync(opened.trade_id)
        edited = await edit_of(world, original, stop="70500", tps=["74000", "76000", "78000"])
        await amending.execute_signal(edited.id)

        async with uow_factory.read_only() as uow:
            waiting = await uow.signals.unacted(
                since=dt.datetime.now(dt.UTC) - dt.timedelta(hours=1)
            )
        assert edited.id not in [int(signal.id) for signal in waiting]
