"""Checking the venue's account settings against the ones we assume.

This exists because of a real failure. The first run of
``scripts/exchange_bracket_demo.py`` against the BingX demo account was rejected
with ``"In the Hedge mode, the 'PositionSide' field can only be set to LONG or
SHORT"`` -- an error about a field no call site in this project sets, on an order
that was correctly formed. The account was simply in hedge mode, and this system
runs one-way.

That is the kind of mismatch that should be one sentence at startup, not a
puzzling rejection at order time, so it is now a read and a check.
"""

from __future__ import annotations

import pytest

from src.db.models.account import ExchangeAccount
from src.domain.enums import Environment, ExchangeCode, PositionMode
from src.exchanges.bingx import BingXAdapter
from src.runtime.exchanges import align_account, check_alignment
from tests.support.ccxt_stub import make_adapter

pytestmark = pytest.mark.unit


def account(position_mode: PositionMode = PositionMode.ONEWAY) -> ExchangeAccount:
    """An in-memory row. No database needed to compare two settings."""
    return ExchangeAccount(
        label="bingx-testnet",
        exchange_code=ExchangeCode.BINGX,
        environment=Environment.TESTNET,
        position_mode=position_mode,
    )


async def test_an_aligned_account_reports_nothing() -> None:
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()
    fake.hedged = False

    assert await check_alignment(adapter, account()) == []


async def test_a_hedge_mode_account_is_reported_before_any_order_is_placed() -> None:
    """One-way is not a preference here: the open-position index depends on it."""
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()
    fake.hedged = True

    problems = await check_alignment(adapter, account())

    assert len(problems) == 1
    assert problems[0].setting == "position mode"
    assert problems[0].declared == "oneway"
    assert problems[0].on_venue == "hedge"
    assert "hedge" in str(problems[0])


async def test_checking_alignment_changes_nothing_on_the_venue() -> None:
    """Connecting to an account must not quietly reconfigure it."""
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()
    fake.hedged = True

    await check_alignment(adapter, account())

    assert [name for name, _ in fake.calls if name == "set_position_mode"] == []


async def test_aligning_applies_the_declared_mode_and_says_what_it_changed() -> None:
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()
    fake.hedged = True

    changed = await align_account(adapter, account())

    assert [problem.setting for problem in changed] == ["position mode"]
    assert [args for name, args in fake.calls if name == "set_position_mode"] == [(False,)]
    assert await check_alignment(adapter, account()) == []


async def test_aligning_an_account_that_is_already_correct_touches_nothing() -> None:
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()
    fake.hedged = False

    assert await align_account(adapter, account()) == []
    assert [name for name, _ in fake.calls if name == "set_position_mode"] == []


async def test_an_account_that_declares_hedge_mode_is_aligned_to_hedge() -> None:
    """The check compares against the row, not against a hardcoded preference."""
    adapter, fake = make_adapter(BingXAdapter)
    await adapter.start()
    fake.hedged = False

    changed = await align_account(adapter, account(PositionMode.HEDGE))

    assert [problem.setting for problem in changed] == ["position mode"]
    assert [args for name, args in fake.calls if name == "set_position_mode"] == [(True,)]
