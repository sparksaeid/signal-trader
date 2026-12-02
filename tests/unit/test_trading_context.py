"""Stored rows in, pure values out.

The ORM rows are built with every field spelled out rather than relying on the
column defaults, because those are applied by the database at flush time and
these tests never touch one. Spelling them out is also what makes the test
readable: it says exactly which stored field becomes which pure one, which is
the whole job of the module under test.
"""

from __future__ import annotations

from dataclasses import fields
from decimal import Decimal

import pytest

from src.db.models.risk_profile import RiskProfile
from src.db.models.signal import ParsedSignal, SignalTarget
from src.domain.enums import (
    EntryMode,
    EntryOrderType,
    LeverageMode,
    MarginMode,
    OnInsufficientMargin,
    RiskMode,
    Side,
    SideFilter,
    SignalType,
    TargetKind,
)
from src.trading.context import (
    SignalNotActionableError,
    gate_settings_from,
    invert_intent,
    risk_settings_from,
    signal_intent_from,
)

pytestmark = pytest.mark.unit


def profile(**overrides: object) -> RiskProfile:
    fields: dict[str, object] = {
        "name": "test",
        "risk_mode": RiskMode.PERCENT_BALANCE,
        "risk_value": Decimal(1),
        "max_risk_pct": Decimal(3),
        "max_sl_distance_pct": Decimal(10),
        "default_sl_pct": Decimal(2),
        "use_signal_sl": True,
        "entry_mode": EntryMode.FIRST_ONLY,
        "max_entries": 3,
        "entry_allocation": [Decimal(50), Decimal(30), Decimal(20)],
        "tp_count": 3,
        "tp_shares": [Decimal(50), Decimal(30), Decimal(20)],
        "leverage_mode": LeverageMode.FROM_SIGNAL_CAPPED,
        "leverage": 5,
        "max_leverage": 20,
        "margin_mode": MarginMode.ISOLATED,
        "slippage_bps": 20,
        "max_margin_utilization_pct": Decimal(50),
        "on_insufficient_margin": OnInsufficientMargin.SHRINK,
        "order_type": EntryOrderType.LIMIT,
        "allow_symbols": [],
        "block_symbols": [],
        "side_filter": SideFilter.BOTH,
        "trade_window_from": 0,
        "trade_window_to": 23,
        "trade_days": [],
        "timezone": "Asia/Tehran",
        "max_signal_age_seconds": 300,
        "daily_sl_limit": 3,
        "daily_loss_usd_limit": None,
        "daily_profit_target_usd": None,
        "max_open_positions": 5,
        "max_open_positions_per_symbol": 1,
        "max_total_notional_usd": None,
        "max_position_notional_usd": None,
        "min_notional_usd": None,
        "cooldown_seconds_per_symbol": 0,
    }
    fields.update(overrides)
    return RiskProfile(**fields)


def signal(**overrides: object) -> ParsedSignal:
    fields: dict[str, object] = {
        "id": 7,
        "raw_message_id": 42,
        "signal_type": SignalType.OPEN,
        "symbol_raw": "BTC",
        "symbol_canonical": "BTC/USDT:USDT",
        "side": Side.LONG,
        "stop_loss": Decimal(95),
        "leverage_hint": 10,
        "confidence": Decimal(1),
    }
    fields.update(overrides)
    return ParsedSignal(**fields)


def targets(*, entries: list[str], tps: list[str]) -> list[SignalTarget]:
    rows = [
        SignalTarget(parsed_signal_id=7, kind=TargetKind.ENTRY, seq=i, price=Decimal(price))
        for i, price in enumerate(entries, start=1)
    ]
    rows += [
        SignalTarget(parsed_signal_id=7, kind=TargetKind.TP, seq=i, price=Decimal(price))
        for i, price in enumerate(tps, start=1)
    ]
    return rows


class TestRiskSettings:
    def test_every_sizing_field_is_carried_across(self) -> None:
        found = risk_settings_from(profile())
        assert found.risk_mode is RiskMode.PERCENT_BALANCE
        assert found.risk_value == Decimal(1)
        assert found.entry_allocation == (Decimal(50), Decimal(30), Decimal(20))
        assert found.tp_shares == (Decimal(50), Decimal(30), Decimal(20))
        assert found.tp_count == 3
        assert found.slippage_bps == Decimal(20)
        assert found.on_insufficient_margin is OnInsufficientMargin.SHRINK

    def test_the_multiplier_scales_the_risk_not_the_quantity(self) -> None:
        """ "Half size on this channel" is a 0.5% profile, not a halved order.

        Scaling the finished quantity instead would leave ``planned_risk_usd``
        describing a position that was never placed, and every risk report would
        be wrong by exactly the multiplier.
        """
        half = risk_settings_from(profile(), size_multiplier=Decimal("0.5"))
        assert half.risk_value == Decimal("0.5")
        # Nothing else moves: the multiplier is one input, not a global scale.
        assert half.max_risk_pct == risk_settings_from(profile()).max_risk_pct

    @pytest.mark.parametrize("bad", ["0", "-1"])
    def test_a_non_positive_multiplier_is_refused(self, bad: str) -> None:
        with pytest.raises(ValueError, match="must be positive"):
            risk_settings_from(profile(), size_multiplier=Decimal(bad))

    def test_slippage_becomes_a_decimal(self) -> None:
        """It is an integer column and a ``Decimal`` everywhere downstream; an
        int reaching the arithmetic would work until it met a division."""
        assert isinstance(risk_settings_from(profile(slippage_bps=7)).slippage_bps, Decimal)


class TestGateSettings:
    def test_every_checking_field_is_carried_across(self) -> None:
        found = gate_settings_from(
            profile(
                block_symbols=["DOGE/USDT:USDT"],
                trade_days=[1, 2, 3],
                daily_loss_usd_limit=Decimal(50),
                cooldown_seconds_per_symbol=600,
            )
        )
        assert found.block_symbols == ("DOGE/USDT:USDT",)
        assert found.trade_days == (1, 2, 3)
        assert found.daily_loss_usd_limit == Decimal(50)
        assert found.cooldown_seconds_per_symbol == 600
        assert found.timezone == "Asia/Tehran"

    def test_the_two_halves_do_not_overlap(self) -> None:
        """A sizing test should never have to invent a trading calendar, and a
        gate test should never have to invent a fee schedule."""
        risk = {f.name for f in fields(risk_settings_from(profile()))}
        gates = {f.name for f in fields(gate_settings_from(profile()))}
        assert not risk & gates


class TestSignalIntent:
    def test_a_stored_parse_becomes_the_value_the_engine_takes(self) -> None:
        found = signal_intent_from(signal(), targets(entries=["100"], tps=["110", "120", "130"]))
        assert found.symbol == "BTC/USDT:USDT"
        assert found.side is Side.LONG
        assert [zone.price for zone in found.entries] == [Decimal(100)]
        assert found.take_profits == (Decimal(110), Decimal(120), Decimal(130))
        assert found.stop_loss == Decimal(95)
        assert found.leverage == 10

    def test_targets_keep_the_order_the_channel_listed_them_in(self) -> None:
        """Sorting into the order they will be *reached* is the ladder's job, and
        it is not the same thing -- a short's targets descend."""
        rows = targets(entries=["100"], tps=["130", "110", "120"])
        found = signal_intent_from(signal(), rows)
        assert found.take_profits == (Decimal(130), Decimal(110), Decimal(120))

    def test_an_entry_zone_survives(self) -> None:
        rows = targets(entries=["100"], tps=[])
        rows[0].price_hi = Decimal(102)
        found = signal_intent_from(signal(), rows)
        assert found.entries[0].is_zone
        assert found.entries[0].high == Decimal(102)

    def test_provenance_is_carried(self) -> None:
        found = signal_intent_from(signal(), targets(entries=["100"], tps=[]))
        assert found.source == {"parsed_signal_id": 7, "raw_message_id": 42}

    @pytest.mark.parametrize("missing", [{"symbol_canonical": None}, {"side": None}])
    def test_a_parse_execution_cannot_use_raises(self, missing: dict) -> None:
        """Not a denial. A denial is a decision about a well-formed signal; this
        is a row missing something execution cannot proceed without."""
        with pytest.raises(SignalNotActionableError):
            signal_intent_from(signal(**missing), targets(entries=["100"], tps=[]))


class TestInversion:
    def test_the_levels_are_mirrored_not_merely_the_side(self) -> None:
        """A long at 100 stopped at 95 is not a short at 100 stopped at 95.

        That stop is on the wrong side of the entry and the geometry check would
        refuse it outright. Reflected through the entry, the distances -- and so
        the risk-to-reward -- are the ones the channel described.
        """
        found = invert_intent(
            signal_intent_from(signal(), targets(entries=["100"], tps=["110", "120"]))
        )
        assert found.side is Side.SHORT
        assert found.stop_loss == Decimal(105)
        assert found.take_profits == (Decimal(90), Decimal(80))
        assert [zone.price for zone in found.entries] == [Decimal(100)]

    def test_risk_to_reward_is_preserved(self) -> None:
        original = signal_intent_from(signal(), targets(entries=["100"], tps=["110"]))
        flipped = invert_intent(original)
        assert abs(original.entries[0].price - original.stop_loss) == abs(
            flipped.entries[0].price - flipped.stop_loss
        )
        assert abs(original.take_profits[0] - original.entries[0].price) == abs(
            flipped.take_profits[0] - flipped.entries[0].price
        )

    def test_a_target_that_reflects_below_zero_is_dropped(self) -> None:
        """More than one whole entry away. Inventing a price for it would be
        inventing a trade, and clamping it to a tick would be worse."""
        found = invert_intent(
            signal_intent_from(signal(), targets(entries=["100"], tps=["110", "250"]))
        )
        assert found.take_profits == (Decimal(90),)

    def test_a_stop_that_reflects_below_zero_is_fatal(self) -> None:
        """A position with no stop is the one thing this system will not open."""
        with pytest.raises(SignalNotActionableError, match="not a price"):
            invert_intent(
                signal_intent_from(
                    signal(stop_loss=Decimal(250)), targets(entries=["100"], tps=["110"])
                )
            )

    def test_every_entry_is_mirrored_not_only_the_one_reflected_through(self) -> None:
        """A ladder has to come out the other way round.

        Every test above this one used a single entry, which is exactly why this
        survived: the pivot is `entries[0]`, so with one entry mirroring it is a
        no-op and `entries=intent.entries` looks right. Give it a ladder and it
        is not. A long scaling *down* into 100/98/96 inverts to a short that
        should scale *up* into 100/102/104 -- the same distances, the other
        direction. Passing the entries through unchanged leaves a short trying
        to add at 98 and 96, below where it started, and the distances the
        docstring promises to preserve are silently not preserved.
        """
        found = invert_intent(
            signal_intent_from(signal(), targets(entries=["100", "98", "96"], tps=["110"]))
        )
        assert found.side is Side.SHORT
        assert [zone.price for zone in found.entries] == [
            Decimal(100),
            Decimal(102),
            Decimal(104),
        ]

    def test_a_laddered_inversion_keeps_the_risk_to_reward_it_promises(self) -> None:
        """The invariant the docstring states, measured from the weighted entry
        rather than from the pivot -- which is the number the position is
        actually sized against."""
        original = signal_intent_from(signal(), targets(entries=["100", "98"], tps=["110"]))
        flipped = invert_intent(original)

        def spread(intent) -> tuple[Decimal, Decimal]:
            entries = [zone.resolve(intent.side) for zone in intent.entries]
            weighted = sum(entries, Decimal(0)) / len(entries)
            return (
                abs(weighted - intent.stop_loss),
                abs(intent.take_profits[0] - weighted),
            )

        assert spread(original) == spread(flipped)

    def test_an_entry_zone_is_mirrored_and_stays_the_right_way_up(self) -> None:
        """Reflection reverses order, so the low edge becomes the high one.

        `EntryZone.__post_init__` refuses a zone whose high is below its low, so
        mirroring the edges without swapping them raises rather than returning
        something wrong -- but it still has to be swapped, not just survived.
        """
        rows = targets(entries=["100"], tps=["120"])
        rows[0].price_hi = Decimal(102)
        found = invert_intent(signal_intent_from(signal(), rows))
        zone = found.entries[0]
        # Pivot is the long's conservative edge, the low: 100. So 100..102
        # reflects to 98..100.
        assert (zone.low, zone.high) == (Decimal(98), Decimal(100))

    def test_inversion_is_recorded_in_the_provenance(self) -> None:
        found = signal_intent_from(signal(), targets(entries=["100"], tps=["110"]), invert=True)
        assert found.source["inverted"] is True
        assert found.side is Side.SHORT

    def test_inverting_twice_returns_the_original_levels(self) -> None:
        """The pivot is the entry, which does not move, so the reflection is its
        own inverse. Nothing relies on this -- it is a check that the rule really
        is a reflection rather than an ad-hoc adjustment. Only the provenance
        differs afterwards, and it should: the intent really was inverted.
        """
        original = signal_intent_from(signal(), targets(entries=["100"], tps=["110", "120"]))
        twice = invert_intent(invert_intent(original))
        assert twice.side is original.side
        assert twice.stop_loss == original.stop_loss
        assert twice.take_profits == original.take_profits
        assert twice.source["inverted"] is True
