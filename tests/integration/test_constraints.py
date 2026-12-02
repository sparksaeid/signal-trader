"""The database must reject each defect the reference projects shipped.

This file is Phase 1's exit criterion. Every test names a real bug from
`Telegram MT Signal Trader`, `Telegram Trader Bot (with proxy)` or
`XT Trader Telegram Bot Final`, and proves the schema now makes it impossible
rather than merely unlikely.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from src.db.models.account import ExchangeAccount
from src.db.models.channel import Channel, ChannelAccountRouting
from src.db.models.message import RawMessage
from src.db.models.order import ExchangeOrder, Fill
from src.db.models.risk_profile import RiskProfile
from src.db.models.signal import ParsedSignal, SignalTarget
from src.db.models.trade import Trade
from src.domain.enums import (
    Environment,
    ExchangeCode,
    OrderPurpose,
    OrderSide,
    OrderType,
    Side,
    SignalType,
    TradeStatus,
)

pytestmark = pytest.mark.integration


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


async def make_account(session, owner, label="main", code=ExchangeCode.PAPER) -> ExchangeAccount:
    account = ExchangeAccount(
        owner_id=owner.id,
        label=label,
        exchange_code=code,
        environment=Environment.PAPER if code is ExchangeCode.PAPER else Environment.TESTNET,
    )
    session.add(account)
    await session.flush()
    return account


async def make_channel(session, owner, tg_chat_id=-100123) -> Channel:
    channel = Channel(owner_id=owner.id, tg_chat_id=tg_chat_id, title="Signals")
    session.add(channel)
    await session.flush()
    return channel


async def make_signal(session, owner, channel) -> ParsedSignal:
    message = RawMessage(
        owner_id=owner.id,
        channel_id=channel.id,
        tg_chat_id=channel.tg_chat_id,
        tg_message_id=1,
        text_body="BTC long",
    )
    session.add(message)
    await session.flush()
    signal = ParsedSignal(
        owner_id=owner.id,
        raw_message_id=message.id,
        signal_type=SignalType.OPEN,
        symbol_canonical="BTC/USDT:USDT",
        side=Side.LONG,
    )
    session.add(signal)
    await session.flush()
    return signal


def make_trade(owner, account, *, status=TradeStatus.OPEN, signal=None, **kw) -> Trade:
    return Trade(
        owner_id=owner.id,
        exchange_account_id=account.id,
        parsed_signal_id=signal.id if signal else None,
        symbol=kw.pop("symbol", "BTC/USDT:USDT"),
        side=kw.pop("side", Side.LONG),
        status=status,
        **kw,
    )


# --------------------------------------------------------------------------
# duplicate execution
# --------------------------------------------------------------------------


async def test_the_same_telegram_message_cannot_be_stored_twice(session, owner):
    """Reference bug: a reposted signal opened the position a second time."""
    channel = await make_channel(session, owner)
    for _ in range(2):
        session.add(
            RawMessage(
                owner_id=owner.id,
                channel_id=channel.id,
                tg_chat_id=channel.tg_chat_id,
                tg_message_id=555,
                text_body="BTC long",
            )
        )
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_an_edit_is_a_separate_revision_not_a_duplicate(session, owner):
    """An edited message is new information, and must be storable."""
    channel = await make_channel(session, owner)
    for revision in (0, 1):
        session.add(
            RawMessage(
                owner_id=owner.id,
                channel_id=channel.id,
                tg_chat_id=channel.tg_chat_id,
                tg_message_id=555,
                edit_revision=revision,
                text_body=f"BTC long v{revision}",
            )
        )
    await session.flush()  # must not raise


async def test_one_signal_cannot_produce_two_trades_on_one_account(session, owner):
    """Reference bug: a retried dispatch placed the same trade twice."""
    account = await make_account(session, owner)
    channel = await make_channel(session, owner)
    signal = await make_signal(session, owner, channel)

    session.add(make_trade(owner, account, signal=signal, status=TradeStatus.CLOSED))
    await session.flush()
    session.add(make_trade(owner, account, signal=signal, status=TradeStatus.CLOSED))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_one_signal_may_fan_out_to_several_accounts(session, owner):
    """Multi-account is the whole point; the constraint must not block it."""
    first = await make_account(session, owner, label="a")
    second = await make_account(session, owner, label="b")
    channel = await make_channel(session, owner)
    signal = await make_signal(session, owner, channel)

    session.add(make_trade(owner, first, signal=signal))
    session.add(make_trade(owner, second, signal=signal))
    await session.flush()  # must not raise


# --------------------------------------------------------------------------
# the max-positions race
# --------------------------------------------------------------------------


async def test_the_same_signal_rung_cannot_open_twice(session, owner):
    """Reference bug, narrowed 2026-09-29: a read-then-write max-positions
    check lost the race.

    The partial unique index makes the second insert fail outright, so the race
    cannot be lost even without a lock. Since a tiered signal became one trade
    per entry rung, the key carries the rung: the same signal may hold two open
    trades as rungs 1 and 2, and what must stay impossible is the same *rung*
    opening twice.
    """
    channel = await make_channel(session, owner)
    signal = await make_signal(session, owner, channel)
    account = await make_account(session, owner)
    session.add(make_trade(owner, account, status=TradeStatus.OPEN, signal=signal))
    await session.flush()
    session.add(make_trade(owner, account, status=TradeStatus.OPENING, signal=signal, entry_seq=1))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_the_other_rung_of_one_signal_may_open_alone(session, owner):
    """A tiered signal is one trade per entry rung: rungs 1 and 2 are two open
    trades on the same symbol and side, and the index must let them."""
    channel = await make_channel(session, owner)
    signal = await make_signal(session, owner, channel)
    account = await make_account(session, owner)
    session.add(make_trade(owner, account, status=TradeStatus.OPEN, signal=signal, entry_seq=1))
    session.add(make_trade(owner, account, status=TradeStatus.OPEN, signal=signal, entry_seq=2))
    await session.flush()  # must not raise


async def test_two_open_trades_of_different_signals_may_share_a_symbol(session, owner):
    """The parallel-position switch lives in the gates, where it can be
    explained and configured; the index no longer decides it. Different
    signals, same symbol and side, both open: legal rows now, and the deny
    decision is the exposure gate's to make.
    """
    channel = await make_channel(session, owner)
    first = await make_signal(session, owner, channel)
    message = RawMessage(
        owner_id=owner.id,
        channel_id=channel.id,
        tg_chat_id=channel.tg_chat_id,
        tg_message_id=2,
        text_body="BTC long again",
    )
    session.add(message)
    await session.flush()
    second = ParsedSignal(
        owner_id=owner.id,
        raw_message_id=message.id,
        signal_type=SignalType.OPEN,
        symbol_canonical="BTC/USDT:USDT",
        side=Side.LONG,
    )
    session.add(second)
    await session.flush()
    account = await make_account(session, owner)
    session.add(make_trade(owner, account, status=TradeStatus.OPEN, signal=first))
    session.add(make_trade(owner, account, status=TradeStatus.OPEN, signal=second))
    await session.flush()  # must not raise


async def test_a_closed_trade_releases_its_slot(session, owner):
    """The index is partial: history must not block the next trade."""
    account = await make_account(session, owner)
    session.add(make_trade(owner, account, status=TradeStatus.CLOSED))
    session.add(make_trade(owner, account, status=TradeStatus.CLOSED))
    await session.flush()
    session.add(make_trade(owner, account, status=TradeStatus.OPEN))
    await session.flush()  # must not raise


async def test_opposite_sides_are_separate_slots(session, owner):
    account = await make_account(session, owner)
    session.add(make_trade(owner, account, side=Side.LONG))
    session.add(make_trade(owner, account, side=Side.SHORT))
    await session.flush()  # must not raise


# --------------------------------------------------------------------------
# orders and fills
# --------------------------------------------------------------------------


async def _order(owner, account, trade, client_order_id: str, **kw) -> ExchangeOrder:
    return ExchangeOrder(
        owner_id=owner.id,
        trade_id=trade.id,
        exchange_account_id=account.id,
        client_order_id=client_order_id,
        symbol="BTC/USDT:USDT",
        purpose=OrderPurpose.ENTRY,
        order_type=OrderType.LIMIT,
        side=OrderSide.BUY,
        amount=Decimal("1"),
        price=Decimal("50000"),
        **kw,
    )


async def test_a_client_order_id_cannot_be_used_twice(session, owner):
    """This is what makes a retry safe: the second attempt cannot become a second order."""
    account = await make_account(session, owner)
    trade = make_trade(owner, account)
    session.add(trade)
    await session.flush()

    session.add(await _order(owner, account, trade, "sst-1-entry-1-abcd"))
    await session.flush()
    session.add(await _order(owner, account, trade, "sst-1-entry-1-abcd"))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_several_orders_may_await_an_exchange_id(session, owner):
    """The exchange-id index is partial, so orders still in INTENT do not collide."""
    account = await make_account(session, owner)
    trade = make_trade(owner, account)
    session.add(trade)
    await session.flush()

    session.add(await _order(owner, account, trade, "sst-1-entry-1-aaaa"))
    session.add(await _order(owner, account, trade, "sst-1-tp-1-bbbb"))
    await session.flush()  # both have exchange_order_id NULL; must not raise


async def test_the_same_fill_cannot_be_recorded_twice(session, owner):
    """Fills arrive over WebSocket and REST both. Double delivery must be a no-op."""
    account = await make_account(session, owner)
    for _ in range(2):
        session.add(
            Fill(
                owner_id=owner.id,
                exchange_account_id=account.id,
                exchange_trade_id="X-1",
                symbol="BTC/USDT:USDT",
                price=Decimal("50000"),
                qty=Decimal("0.1"),
                traded_at=dt.datetime.now(dt.UTC),
            )
        )
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_an_order_cannot_be_filled_beyond_its_size(session, owner):
    account = await make_account(session, owner)
    trade = make_trade(owner, account)
    session.add(trade)
    await session.flush()

    session.add(await _order(owner, account, trade, "sst-1-entry-1-cccc", filled=Decimal("2")))
    with pytest.raises(IntegrityError):
        await session.flush()


# --------------------------------------------------------------------------
# risk profile shape
# --------------------------------------------------------------------------


def _profile(owner, **kw) -> RiskProfile:
    base = {
        "owner_id": owner.id,
        "name": kw.pop("name", "p"),
        "tp_count": 3,
        "tp_shares": [Decimal("50"), Decimal("30"), Decimal("20")],
        "max_entries": 1,
        "entry_allocation": [Decimal("100")],
    }
    base.update(kw)
    return RiskProfile(**base)


async def test_take_profit_shares_must_sum_to_one_hundred(session, owner):
    """Otherwise a position is left partly open with nothing to close it."""
    session.add(_profile(owner, tp_shares=[Decimal("50"), Decimal("30"), Decimal("10")]))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_take_profit_share_count_must_match_the_target_count(session, owner):
    session.add(
        _profile(owner, tp_count=2, tp_shares=[Decimal("50"), Decimal("30"), Decimal("20")])
    )
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_entry_allocation_must_sum_to_one_hundred(session, owner):
    """The guard against the reference's 3x-risk bug, at the schema level:
    entries divide one budget, they do not each get a full one."""
    session.add(_profile(owner, max_entries=2, entry_allocation=[Decimal("100"), Decimal("100")]))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_a_valid_profile_is_accepted(session, owner):
    session.add(_profile(owner, name="ok"))
    await session.flush()  # must not raise


async def test_max_leverage_cannot_be_below_leverage(session, owner):
    session.add(_profile(owner, name="lev", leverage=20, max_leverage=5))
    with pytest.raises(IntegrityError):
        await session.flush()


# --------------------------------------------------------------------------
# accounts and routing
# --------------------------------------------------------------------------


async def test_the_same_api_key_cannot_be_added_twice_for_one_environment(session, owner):
    account = await make_account(session, owner, label="a", code=ExchangeCode.BINGX)
    account.key_fingerprint = "deadbeef"
    second = await make_account(session, owner, label="b", code=ExchangeCode.BINGX)
    second.key_fingerprint = "deadbeef"
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_one_api_key_may_serve_both_demo_and_live(session, owner):
    """On BingX a single credential trades both, and the schema must allow it.

    ``set_sandbox_mode(True)`` swaps the hostname to ``open-api-vst.bingx.com``
    and the very same key trades virtual VST there. They stay two account rows
    -- separate balances, separate positions, separate order history, and
    conflating them would corrupt every report -- but one key covers both.

    The original constraint omitted ``environment`` and so forbade exactly the
    setup the venue is built for: the second registration failed on a uniqueness
    error that read as though it had caught a duplicate.
    """
    demo = ExchangeAccount(
        owner_id=owner.id,
        label="bingx-demo",
        exchange_code=ExchangeCode.BINGX,
        environment=Environment.TESTNET,
        key_fingerprint="samekey",
    )
    live = ExchangeAccount(
        owner_id=owner.id,
        label="bingx-live",
        exchange_code=ExchangeCode.BINGX,
        environment=Environment.LIVE,
        key_fingerprint="samekey",
    )
    session.add_all([demo, live])
    await session.flush()

    assert demo.id != live.id
    assert demo.environment is not live.environment


async def test_a_paper_account_cannot_carry_a_live_environment(session, owner):
    """Nothing should be able to quietly promote paper trading to real money."""
    session.add(
        ExchangeAccount(
            owner_id=owner.id,
            label="mislabelled",
            exchange_code=ExchangeCode.PAPER,
            environment=Environment.LIVE,
        )
    )
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_a_channel_routes_to_an_account_at_most_once(session, owner):
    account = await make_account(session, owner)
    channel = await make_channel(session, owner)
    for _ in range(2):
        session.add(
            ChannelAccountRouting(
                owner_id=owner.id, channel_id=channel.id, exchange_account_id=account.id
            )
        )
    with pytest.raises(IntegrityError):
        await session.flush()


# --------------------------------------------------------------------------
# trades and signals
# --------------------------------------------------------------------------


async def test_a_denied_trade_must_carry_a_reason(session, owner):
    """A deny with no code makes the Mini App unable to explain itself."""
    account = await make_account(session, owner)
    session.add(make_trade(owner, account, status=TradeStatus.DENIED))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_a_reason_without_a_denial_is_also_rejected(session, owner):
    account = await make_account(session, owner)
    session.add(make_trade(owner, account, status=TradeStatus.OPEN, deny_reason="daily_sl_limit"))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_a_trade_cannot_close_more_than_it_filled(session, owner):
    account = await make_account(session, owner)
    session.add(make_trade(owner, account, filled_qty=Decimal("1"), closed_qty=Decimal("2")))
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_signal_targets_are_unique_per_kind_and_position(session, owner):
    channel = await make_channel(session, owner)
    signal = await make_signal(session, owner, channel)
    for _ in range(2):
        session.add(
            SignalTarget(parsed_signal_id=signal.id, kind="tp", seq=1, price=Decimal("51000"))
        )
    with pytest.raises(IntegrityError):
        await session.flush()


async def test_an_entry_zone_must_not_be_inverted(session, owner):
    channel = await make_channel(session, owner)
    signal = await make_signal(session, owner, channel)
    session.add(
        SignalTarget(
            parsed_signal_id=signal.id,
            kind="entry",
            seq=1,
            price=Decimal("50200"),
            price_hi=Decimal("50000"),
        )
    )
    with pytest.raises(IntegrityError):
        await session.flush()
