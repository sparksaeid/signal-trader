"""One trade per entry rung.

The pure half of the client's tiered-signal decision: which rungs become
trades, and what share of the risk budget each carries. The executor walks the
tuple this returns; everything here is values, so the arithmetic is tested
without a database or a clock.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.domain.enums import Side
from src.domain.money import ONE
from src.domain.signal import EntryZone, SignalIntent, split_by_entry

pytestmark = pytest.mark.unit


def intent(**overrides: object) -> SignalIntent:
    values: dict[str, object] = {
        "symbol": "BTC/USDT:USDT",
        "side": Side.LONG,
        "entries": (EntryZone(price=Decimal("68000")), EntryZone(price=Decimal("66000"))),
        "take_profits": (Decimal("70000"), Decimal("72000")),
        "stop_loss": Decimal("65000"),
        "source": {"parsed_signal_id": 7},
    }
    values.update(overrides)
    return SignalIntent(**values)  # type: ignore[arg-type]


def test_a_market_entry_is_one_trade() -> None:
    split = split_by_entry(
        intent(entries=(), market_entry=True), max_entries=2, allocation=(ONE * 50, ONE * 50)
    )
    assert len(split) == 1
    assert split[0][1] == ONE


def test_a_single_entry_is_one_trade_with_the_whole_budget() -> None:
    single = intent(entries=(EntryZone(price=Decimal("68000")),))
    split = split_by_entry(single, max_entries=2, allocation=(Decimal(50), Decimal(50)))
    assert len(split) == 1
    assert split[0][1] == ONE
    assert split[0][0] is single


def test_two_entries_become_two_trades_split_by_allocation() -> None:
    split = split_by_entry(intent(), max_entries=2, allocation=(Decimal("66.67"), Decimal("33.33")))
    assert [seq for (sub, _) in split for seq in [sub.source["entry_seq"]]] == [1, 2]
    assert all(sub.source["entry_total"] == 2 for sub, _ in split)
    assert split[0][1] == pytest.approx(Decimal("0.6667"))
    assert split[1][1] == pytest.approx(Decimal("0.3333"))
    # Each trade keeps the signal's own stop and targets, and carries only its
    # own rung.
    assert split[0][0].entries[0].price == Decimal("68000")
    assert split[1][0].entries[0].price == Decimal("66000")
    assert split[0][0].stop_loss == Decimal("65000")
    assert split[0][0].take_profits == (Decimal("70000"), Decimal("72000"))
    assert split[0][0].side is Side.LONG


def test_more_rungs_than_the_cap_uses_the_first_cap_entries_renormalised() -> None:
    three = intent(
        entries=(
            EntryZone(price=Decimal("1")),
            EntryZone(price=Decimal("2")),
            EntryZone(price=Decimal("3")),
        )
    )
    split = split_by_entry(three, max_entries=2, allocation=(Decimal(50), Decimal(30), Decimal(20)))
    assert len(split) == 2
    assert split[0][1] == pytest.approx(Decimal("0.625"))
    assert split[1][1] == pytest.approx(Decimal("0.375"))


def test_shares_sum_to_one_even_when_the_allocation_does_not() -> None:
    split = split_by_entry(intent(), max_entries=2, allocation=(Decimal(10), Decimal(30)))
    total = sum((share for _, share in split), Decimal(0))
    assert total == pytest.approx(1)


def test_a_mismatched_allocation_falls_back_to_equal_shares() -> None:
    split = split_by_entry(intent(), max_entries=2, allocation=())
    assert [share for _, share in split] == [Decimal("0.5"), Decimal("0.5")]
