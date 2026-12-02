"""What a live position's protective orders ought to be.

The pure half of the bracket manager: rows and a market spec in, desired legs
out. Every rule that decides where real money's protection sits is checked here
without a venue, for the same reason the gates and the sizing are pure.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.db.models.trade import PositionLeg, Trade
from src.domain.brackets import TargetLeg
from src.domain.enums import LegKind, LegStatus, OrderPurpose, Side
from src.exchanges.models import SymbolSpec
from src.trading.bracket import coalesce_below_minimum, plan_ladder, plan_protection

pytestmark = pytest.mark.unit

SYMBOL = "BTC/USDT:USDT"

#: The real BingX BTC rules. ``min_qty`` of 0.0001 BTC is worth roughly 7 USDT
#: at these prices, so it -- not the 2 USDT ``min_notional`` -- is the binding
#: floor, which is exactly the case the reference gets wrong.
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
)

#: A market with no floors at all, for tests about splitting rather than about
#: minimums.
FRICTIONLESS = SymbolSpec(
    symbol=SYMBOL,
    exchange_symbol="BTC-USDT",
    base="BTC",
    quote="USDT",
    settle="USDT",
    tick_size=Decimal("0.01"),
    step_size=Decimal("0.00000001"),
)


def trade(**overrides: object) -> Trade:
    fields: dict[str, object] = {
        "id": 1,
        "exchange_account_id": 1,
        "symbol": SYMBOL,
        "side": Side.LONG,
        "filled_qty": Decimal(1),
        "closed_qty": Decimal(0),
        "sl_price": Decimal(95),
        "sl_confirmed": False,
    }
    fields.update(overrides)
    return Trade(**fields)


def legs(*, stop: str = "95", tps: list[tuple[str, str]] | None = None) -> list[PositionLeg]:
    """A stop leg plus ``(price, share_pct)`` take-profit rungs."""
    rows = [
        PositionLeg(
            id=100,
            trade_id=1,
            kind=LegKind.SL,
            leg_index=1,
            target_price=Decimal(stop),
            planned_qty=Decimal(1),
            status=LegStatus.PENDING,
        )
    ]
    for index, (price, share) in enumerate(tps or [], start=1):
        rows.append(
            PositionLeg(
                id=200 + index,
                trade_id=1,
                kind=LegKind.TP,
                leg_index=index,
                target_price=Decimal(price),
                share_pct=Decimal(share),
                planned_qty=Decimal(0),
                status=LegStatus.PENDING,
            )
        )
    return rows


LADDER = [("110", "50"), ("120", "30"), ("130", "20")]


class TestCoalescingRaisesARungAboveItsPlan:
    """The precondition behind `_write_intents` rewriting `planned_qty`.

    `position_leg` CHECKs `filled_qty <= planned_qty`. A rung the venue would
    refuse for size is folded into the next one along, so the survivor is placed
    for more than its row planned -- and until `_write_intents` moved the plan
    with it, that fill could not be written at all: an IntegrityError on the
    flush that records it, repeating on every reconcile, with the position
    closed on the venue and still open here.

    This pins the arithmetic that makes the rewrite necessary. Remove the
    rewrite and the integration suite is what fails; remove the coalescing and
    this is.
    """

    def test_a_folded_rung_hands_its_size_to_the_next_one(self) -> None:
        # At a price near 110 the binding floor is the 2 USDT notional, about
        # 0.0182. A 0.05 position splits 50/30/20 into 0.025/0.015/0.010, so the
        # second and third rungs are both under it.
        total = Decimal("0.05")
        rows = legs(tps=LADDER)
        shares = {1: Decimal("0.5"), 2: Decimal("0.3"), 3: Decimal("0.2")}
        for row in rows:
            if row.kind is LegKind.TP:
                # What the executor stored when the position was planned.
                row.planned_qty = total * shares[row.leg_index]

        desired = plan_ladder(
            trade=trade(filled_qty=total, closed_qty=Decimal(0)),
            legs=rows,
            spec=BTC,
        )

        by_id = {row.id: row for row in rows}
        exceeding = [
            (leg.index, leg.qty, by_id[leg.position_leg_id].planned_qty)
            for leg in desired
            if leg.position_leg_id in by_id and leg.qty > by_id[leg.position_leg_id].planned_qty
        ]
        assert exceeding, (
            "coalescing must hand the folded rung's size to a survivor -- if it "
            "no longer does, the planned_qty rewrite guards nothing"
        )


class TestStop:
    def test_the_stop_covers_everything_the_position_still_holds(self) -> None:
        found = plan_protection(trade=trade(), legs=legs(), spec=FRICTIONLESS)
        stop = next(leg for leg in found if leg.kind is LegKind.SL)
        assert stop.qty == Decimal(1)
        assert stop.price == Decimal(95)
        assert stop.purpose is OrderPurpose.SL

    def test_a_partly_closed_position_gets_a_smaller_stop(self) -> None:
        """Sized from what is left, not from what was planned. The Binance
        reference replaces its stop using the pre-take-profit volume, so the
        replacement is rejected as oversized -- after the old one is gone."""
        found = plan_protection(
            trade=trade(filled_qty=Decimal(1), closed_qty=Decimal("0.4")),
            legs=legs(),
            spec=FRICTIONLESS,
        )
        assert next(leg for leg in found if leg.kind is LegKind.SL).qty == Decimal("0.6")

    def test_a_flat_position_needs_nothing(self) -> None:
        found = plan_protection(
            trade=trade(filled_qty=Decimal(1), closed_qty=Decimal(1)),
            legs=legs(),
            spec=FRICTIONLESS,
        )
        assert found == []

    def test_a_trade_with_no_stop_price_plans_nothing(self) -> None:
        """Fail closed and visibly. Planning a ladder with no stop would be a
        position whose only exit is a target it may never reach."""
        assert plan_protection(trade=trade(sl_price=None), legs=legs(), spec=FRICTIONLESS) == []


class TestLadder:
    def test_the_rungs_split_the_position_by_their_shares(self) -> None:
        found = plan_ladder(trade=trade(), legs=legs(tps=LADDER), spec=FRICTIONLESS)
        assert [leg.qty for leg in found] == [Decimal("0.5"), Decimal("0.3"), Decimal("0.2")]
        assert [leg.price for leg in found] == [Decimal(110), Decimal(120), Decimal(130)]

    def test_the_rungs_always_add_up_to_the_whole_position(self) -> None:
        """A ladder that does not close the position leaves dust it can never
        trade out of -- a trade stuck 'open' at a quantity below the minimum."""
        for filled in ("1", "0.3", "0.07", "1.999"):
            rows = plan_ladder(
                trade=trade(filled_qty=Decimal(filled)), legs=legs(tps=LADDER), spec=FRICTIONLESS
            )
            assert sum((leg.qty for leg in rows), Decimal(0)) == Decimal(filled)

    def test_a_partly_filled_entry_produces_a_partly_sized_ladder(self) -> None:
        """The Binance reference sizes from the plan and places brackets only on
        a full fill, so a 30% fill gets no target and no stop at all."""
        found = plan_ladder(
            trade=trade(filled_qty=Decimal("0.3")), legs=legs(tps=LADDER), spec=FRICTIONLESS
        )
        assert sum((leg.qty for leg in found), Decimal(0)) == Decimal("0.3")

    def test_a_filled_rung_drops_out_and_its_share_goes_to_the_rest(self) -> None:
        """Once a rung has filled it is done. Recomputing it back in would place
        an order at a price the market has already gone through, which fills
        immediately -- defensible arithmetic, and not what anybody meant.
        """
        rows = legs(tps=LADDER)
        rows[1].status = LegStatus.FILLED  # tp1, 50%
        found = plan_ladder(
            trade=trade(filled_qty=Decimal(1), closed_qty=Decimal("0.5")),
            legs=rows,
            spec=FRICTIONLESS,
        )
        assert [leg.index for leg in found] == [2, 3]
        assert sum((leg.qty for leg in found), Decimal(0)) == Decimal("0.5")
        # 30:20 renormalised over what is left.
        assert found[0].qty == Decimal("0.3")
        assert found[1].qty == Decimal("0.2")

    def test_the_leg_index_follows_the_row_not_the_ladder_position(self) -> None:
        """After tp1 fills, the first remaining rung is still tp2. Renumbering it
        would make the notification say a target was hit twice."""
        rows = legs(tps=LADDER)
        rows[1].status = LegStatus.FILLED
        found = plan_ladder(trade=trade(closed_qty=Decimal("0.5")), legs=rows, spec=FRICTIONLESS)
        assert found[0].index == 2
        assert found[0].position_leg_id == 202

    def test_a_short_ladder_runs_downward(self) -> None:
        found = plan_ladder(
            trade=trade(side=Side.SHORT, sl_price=Decimal(105)),
            legs=legs(tps=[("90", "50"), ("80", "30"), ("70", "20")]),
            spec=FRICTIONLESS,
        )
        assert [leg.price for leg in found] == [Decimal(90), Decimal(80), Decimal(70)]

    def test_no_targets_means_no_ladder(self) -> None:
        assert plan_ladder(trade=trade(), legs=legs(), spec=FRICTIONLESS) == []


class TestMinimums:
    def rungs(self, *pairs: tuple[str, str]) -> list[TargetLeg]:
        return [
            TargetLeg(index=i, price=Decimal(price), qty=Decimal(qty), share_pct=Decimal(0))
            for i, (price, qty) in enumerate(pairs, start=1)
        ]

    def test_a_rung_below_the_venue_minimum_is_folded_forward(self) -> None:
        """Not sent and rejected, and not silently dropped either.

        Dropping it would leave the ladder short of the position; sending it
        wastes a round trip on an order the venue always refuses.
        """
        notes: list[str] = []
        found = coalesce_below_minimum(
            self.rungs(("110000", "0.00005"), ("120000", "0.0002")), spec=BTC, notes=notes
        )
        assert [leg.qty for leg in found] == [Decimal("0.00025")]
        assert found[0].price == Decimal(120000)
        assert "below the venue minimum" in notes[0]

    def test_the_total_is_preserved_whatever_is_merged(self) -> None:
        for shape in (
            (("110000", "0.00005"), ("120000", "0.00005"), ("130000", "0.0003")),
            (("110000", "0.0003"), ("120000", "0.00002"), ("130000", "0.00002")),
            (("110000", "0.001"), ("120000", "0.001"), ("130000", "0.001")),
        ):
            before = sum((Decimal(qty) for _price, qty in shape), Decimal(0))
            after = sum(
                (leg.qty for leg in coalesce_below_minimum(self.rungs(*shape), spec=BTC)),
                Decimal(0),
            )
            assert after == before

    def test_a_tail_too_small_on_its_own_goes_backwards(self) -> None:
        """Merging forward keeps the last rung whole, so when it is the last rung
        that is too small there is nowhere forward to go."""
        found = coalesce_below_minimum(
            self.rungs(("110000", "0.001"), ("120000", "0.00001")), spec=BTC
        )
        assert [leg.qty for leg in found] == [Decimal("0.00101")]
        assert found[0].price == Decimal(110000)

    def test_a_position_too_small_for_any_rung_gets_no_ladder(self) -> None:
        """It runs to its stop, and the reason is said out loud rather than left
        for the owner to notice that no target ever appeared."""
        notes: list[str] = []
        found = coalesce_below_minimum(self.rungs(("110000", "0.00001")), spec=BTC, notes=notes)
        assert found == []
        assert "run to its stop" in notes[-1]

    def test_rungs_above_the_minimum_are_untouched(self) -> None:
        given = self.rungs(("110000", "0.5"), ("120000", "0.3"))
        assert coalesce_below_minimum(given, spec=BTC) == given

    def test_nothing_in_nothing_out(self) -> None:
        assert coalesce_below_minimum([], spec=BTC) == []
