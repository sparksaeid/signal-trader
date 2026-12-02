"""Billing stops entries, never protection."""

from __future__ import annotations

import datetime as dt

import pytest

from src.billing.service import entitlements_of
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import SubscriptionStatus, TradeStatus
from src.trading.bracket import BracketManager
from src.trading.executor import Executor
from tests.support.world import World

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def _expire(uow_factory: UnitOfWorkFactory) -> None:
    async with uow_factory() as uow:
        row = await uow.subscriptions.current()
        assert row is not None
        row.period_end = dt.datetime.now(dt.UTC) - dt.timedelta(days=1)
        row.status = SubscriptionStatus.ACTIVE


async def test_an_expired_subscription_denies_a_new_entry(
    world: World, executor: Executor, uow_factory: UnitOfWorkFactory
) -> None:
    signal = await world.signal()
    await _expire(uow_factory)

    outcomes = await executor.execute_signal(signal.id)
    assert outcomes == []

    async with uow_factory.read_only() as uow:
        row = await uow.signals.get(signal.id)
        assert row is not None
        assert row.route_denial_code == "subscription_inactive"


async def test_an_open_position_keeps_its_protection_after_expiry(
    world: World,
    executor: Executor,
    brackets: BracketManager,
    uow_factory: UnitOfWorkFactory,
) -> None:
    signal = await world.signal()
    outcome = (await executor.open_trade(signal.id, world.route))[0]
    assert outcome.opened, outcome.detail

    await _expire(uow_factory)

    async with uow_factory.read_only() as uow:
        trade = await uow.trades.get(outcome.trade_id or 0)
        assert trade is not None
        assert trade.status in (TradeStatus.OPEN, TradeStatus.OPENING)

    report = await brackets.sync(outcome.trade_id or 0)
    # The bracket manager did not ask billing anything; it either found the
    # protection correct or repaired it. What it must not do is refuse because
    # the subscription ended.
    assert not report.failed
    assert report.protected is True


async def test_entitlements_are_read_from_the_clock(
    world: World, uow_factory: UnitOfWorkFactory
) -> None:
    async with uow_factory.read_only() as uow:
        ent = await entitlements_of(uow)
    assert ent.can_trade is True

    await _expire(uow_factory)
    async with uow_factory.read_only() as uow:
        ent = await entitlements_of(uow)
    assert ent.can_trade is False
    assert ent.can_read is True
