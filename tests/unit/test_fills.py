"""Deriving a trade from its order rows.

The rule under test is that nothing is counted. Every path that learns about a
fill writes the fact onto an order row and then recomputes the trade from all of
them, so applying the same event twice gives the same answer twice -- which is
what makes "at least once" delivery safe to build on.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.db.models.order import ExchangeOrder, Fill
from src.db.models.trade import PositionLeg, Trade
from src.domain.enums import (
    ExitReason,
    LegKind,
    LegStatus,
    OrderPurpose,
    OrderSide,
    OrderStatus,
    OrderType,
    Side,
    TradeStatus,
)
from src.trading.fills import apply, newly_filled_targets, recompute, sync_legs

pytestmark = pytest.mark.unit

SYMBOL = "BTC/USDT:USDT"


def trade(**overrides: object) -> Trade:
    fields: dict[str, object] = {
        "id": 1,
        "exchange_account_id": 1,
        "symbol": SYMBOL,
        "side": Side.LONG,
        "status": TradeStatus.OPENING,
        "filled_qty": Decimal(0),
        "closed_qty": Decimal(0),
        "sl_price": Decimal(70_000),
        "initial_sl_price": Decimal(70_000),
        "avg_entry_price": None,
        "opened_at": None,
        "closed_at": None,
        "exit_reason": None,
        "realized_pnl": Decimal(0),
        "fees_paid": Decimal(0),
    }
    fields.update(overrides)
    return Trade(**fields)


def order(
    purpose: OrderPurpose,
    *,
    amount: str,
    filled: str = "0",
    price: str | None = None,
    status: OrderStatus = OrderStatus.OPEN,
    leg_id: int | None = None,
    order_id: int = 1,
) -> ExchangeOrder:
    return ExchangeOrder(
        id=order_id,
        trade_id=1,
        position_leg_id=leg_id,
        exchange_account_id=1,
        client_order_id=f"sst-1-{purpose.value}-1-abcd1234",
        symbol=SYMBOL,
        purpose=purpose,
        order_type=OrderType.MARKET,
        side=OrderSide.BUY if purpose is OrderPurpose.ENTRY else OrderSide.SELL,
        reduce_only=purpose is not OrderPurpose.ENTRY,
        amount=Decimal(amount),
        filled=Decimal(filled),
        avg_fill_price=Decimal(price) if price else None,
        status=status,
    )


class TestQuantities:
    def test_a_filled_entry_opens_the_trade(self) -> None:
        found = recompute(
            trade(),
            [
                order(
                    OrderPurpose.ENTRY,
                    amount="1",
                    filled="1",
                    price="72000",
                    status=OrderStatus.FILLED,
                )
            ],
        )
        assert found.filled_qty == Decimal(1)
        assert found.closed_qty == Decimal(0)
        assert found.status is TradeStatus.OPEN
        assert found.avg_entry_price == Decimal(72_000)

    def test_a_partial_entry_fill_is_a_smaller_position_not_no_position(self) -> None:
        """The Binance reference places brackets only when the entry reports
        ``closed``, so a 30% fill is a real position with no stop, for ever."""
        found = recompute(
            trade(),
            [order(OrderPurpose.ENTRY, amount="1", filled="0.3", price="72000")],
        )
        assert found.filled_qty == Decimal("0.3")
        assert found.status is TradeStatus.OPEN

    def test_several_entry_legs_average_by_weight(self) -> None:
        found = recompute(
            trade(),
            [
                order(OrderPurpose.ENTRY, amount="0.5", filled="0.5", price="72000", order_id=1),
                order(OrderPurpose.ENTRY, amount="0.5", filled="0.5", price="70000", order_id=2),
            ],
        )
        assert found.filled_qty == Decimal(1)
        assert found.avg_entry_price == Decimal(71_000)

    def test_a_take_profit_fill_scales_the_position_out(self) -> None:
        found = recompute(
            trade(status=TradeStatus.OPEN),
            [
                order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000", order_id=1),
                order(OrderPurpose.TP, amount="0.5", filled="0.5", price="74000", order_id=2),
            ],
        )
        assert found.closed_qty == Decimal("0.5")
        assert found.remaining_qty == Decimal("0.5")
        assert found.status is TradeStatus.SCALING_OUT

    def test_closing_more_than_was_opened_is_clamped(self) -> None:
        """A venue can report a closing fill fractionally over on a rounding.
        A negative remainder would fail the database CHECK instead of being
        noticed here."""
        found = recompute(
            trade(status=TradeStatus.OPEN),
            [
                order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000", order_id=1),
                order(OrderPurpose.SL, amount="1", filled="1.0000001", order_id=2),
            ],
        )
        assert found.closed_qty == found.filled_qty
        assert found.remaining_qty == Decimal(0)


class TestIdempotence:
    def test_recomputing_twice_gives_the_same_answer(self) -> None:
        """The property the whole module exists for. An increment applied twice
        is a position the database believes is double the size it is."""
        rows = [
            order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000", order_id=1),
            order(OrderPurpose.TP, amount="0.5", filled="0.5", order_id=2),
        ]
        subject = trade(status=TradeStatus.OPEN)
        first = recompute(subject, rows)
        apply(subject, first)
        second = recompute(subject, rows)
        apply(subject, second)
        assert (first.filled_qty, first.closed_qty) == (second.filled_qty, second.closed_qty)
        assert subject.closed_qty == Decimal("0.5")

    def test_the_open_and_close_times_are_stamped_once(self) -> None:
        """They are when it *first* happened. A later recomputation that moved
        nothing must not shift them forward."""
        subject = trade()
        rows = [order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000")]
        apply(subject, recompute(subject, rows))
        opened = subject.opened_at
        apply(subject, recompute(subject, rows))
        assert subject.opened_at == opened

    def test_apply_reports_whether_anything_moved(self) -> None:
        subject = trade()
        rows = [order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000")]
        assert apply(subject, recompute(subject, rows)) is True
        assert apply(subject, recompute(subject, rows)) is False


class TestStatus:
    def test_a_fully_closed_position_closes(self) -> None:
        found = recompute(
            trade(status=TradeStatus.OPEN),
            [
                order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000", order_id=1),
                order(
                    OrderPurpose.TP,
                    amount="1",
                    filled="1",
                    status=OrderStatus.FILLED,
                    order_id=2,
                ),
            ],
        )
        assert found.status is TradeStatus.CLOSED
        assert found.exit_reason is ExitReason.TP

    def test_a_rejected_entry_that_never_filled_is_a_failure(self) -> None:
        found = recompute(
            trade(),
            [order(OrderPurpose.ENTRY, amount="1", status=OrderStatus.REJECTED)],
        )
        assert found.status is TradeStatus.FAILED

    def test_a_cancelled_entry_that_never_filled_is_a_cancellation(self) -> None:
        found = recompute(
            trade(),
            [order(OrderPurpose.ENTRY, amount="1", status=OrderStatus.CANCELLED)],
        )
        assert found.status is TradeStatus.CANCELLED

    def test_a_resting_entry_stays_where_it_is(self) -> None:
        found = recompute(trade(), [order(OrderPurpose.ENTRY, amount="1")])
        assert found.status is TradeStatus.OPENING

    @pytest.mark.parametrize(
        "held",
        [TradeStatus.EMERGENCY_CLOSING, TradeStatus.PROTECTION_FAILED, TradeStatus.DENIED],
    )
    def test_a_deliberate_status_is_never_derived_away(self, held: TradeStatus) -> None:
        """Somebody decided that. A recomputation must not quietly undo it
        because the arithmetic looks ordinary."""
        found = recompute(
            trade(status=held),
            [order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000")],
        )
        assert found.status is held


class TestExitReason:
    def test_a_stop_that_never_moved_is_a_plain_stop(self) -> None:
        found = recompute(
            trade(status=TradeStatus.OPEN, sl_price=Decimal(70_000)),
            [
                order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000", order_id=1),
                order(OrderPurpose.SL, amount="1", filled="1", order_id=2),
            ],
        )
        assert found.exit_reason is ExitReason.SL

    def test_a_stop_that_had_trailed_is_reported_as_such(self) -> None:
        """The order looks identical either way -- a stop that has been moved is
        still a stop. Reporting a trailed exit as a plain loss is how an equity
        curve stops matching the account."""
        found = recompute(
            trade(
                status=TradeStatus.OPEN,
                sl_price=Decimal(72_000),
                initial_sl_price=Decimal(70_000),
            ),
            [
                order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000", order_id=1),
                order(OrderPurpose.SL, amount="1", filled="1", order_id=2),
            ],
        )
        assert found.exit_reason is ExitReason.TRAILING_SL

    def test_a_manual_close_says_manual(self) -> None:
        found = recompute(
            trade(status=TradeStatus.OPEN),
            [
                order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000", order_id=1),
                order(OrderPurpose.CLOSE, amount="1", filled="1", order_id=2),
            ],
        )
        assert found.exit_reason is ExitReason.MANUAL


class TestLegs:
    def leg(self, index: int, planned: str, *, leg_id: int) -> PositionLeg:
        return PositionLeg(
            id=leg_id,
            trade_id=1,
            kind=LegKind.TP,
            leg_index=index,
            target_price=Decimal(74_000),
            planned_qty=Decimal(planned),
            filled_qty=Decimal(0),
            status=LegStatus.ACTIVE,
        )

    def test_a_leg_whose_order_filled_is_marked_filled(self) -> None:
        legs = [self.leg(1, "0.5", leg_id=201)]
        changed = sync_legs(
            legs,
            [
                order(
                    OrderPurpose.TP,
                    amount="0.5",
                    filled="0.5",
                    status=OrderStatus.FILLED,
                    leg_id=201,
                )
            ],
        )
        assert changed == legs
        assert legs[0].status is LegStatus.FILLED
        assert legs[0].hit_at is not None
        assert newly_filled_targets(changed) == legs

    def test_a_leg_grows_its_plan_to_what_its_orders_closed(self) -> None:
        """A stop that fires partially and is re-placed for the remainder
        accumulates both generations under one SL leg -- trade 318's stop
        closed 23529, was re-placed for 24780, and the venue closed that too.
        The plan was stale, not the books; growing it is what keeps the row's
        own CHECK from killing the reconciler's whole sweep."""
        legs = [self.leg(1, "24780", leg_id=201)]
        changed = sync_legs(
            legs,
            [
                # Both generations hang off the same leg on every later refresh.
                order(
                    OrderPurpose.SL,
                    amount="48309",
                    filled="23529",
                    status=OrderStatus.FILLED,
                    leg_id=201,
                ),
                order(
                    OrderPurpose.SL,
                    amount="24780",
                    filled="24780",
                    status=OrderStatus.FILLED,
                    leg_id=201,
                ),
            ],
        )
        assert changed == legs
        assert legs[0].planned_qty == Decimal("48309")
        assert legs[0].filled_qty == Decimal("48309")
        assert legs[0].status is LegStatus.FILLED

    def test_a_leg_is_matched_by_row_never_by_price(self) -> None:
        """MT matches a fill to a rung by comparing prices to within 1e-6, which
        is a forex assumption -- a crypto trigger order fills somewhere other
        than its trigger routinely."""
        legs = [self.leg(1, "0.5", leg_id=201)]
        assert (
            sync_legs(legs, [order(OrderPurpose.TP, amount="0.5", filled="0.5", leg_id=999)]) == []
        )
        assert legs[0].status is LegStatus.ACTIVE

    def test_syncing_twice_reports_no_second_change(self) -> None:
        legs = [self.leg(1, "0.5", leg_id=201)]
        rows = [
            order(
                OrderPurpose.TP, amount="0.5", filled="0.5", status=OrderStatus.FILLED, leg_id=201
            )
        ]
        assert sync_legs(legs, rows)
        assert sync_legs(legs, rows) == []

    def test_a_partly_filled_leg_is_active_not_filled(self) -> None:
        legs = [self.leg(1, "0.5", leg_id=201)]
        sync_legs(legs, [order(OrderPurpose.TP, amount="0.5", filled="0.2", leg_id=201)])
        assert legs[0].status is LegStatus.ACTIVE
        assert legs[0].filled_qty == Decimal("0.2")


class TestAccounting:
    def test_pnl_and_fees_come_from_the_venue(self) -> None:
        """Trusted over anything computed here: the venue is the one holding the
        money. The XT reference records neither, so no P&L report is possible."""
        fills = [
            Fill(
                exchange_account_id=1,
                exchange_trade_id="t1",
                symbol=SYMBOL,
                price=Decimal(74_000),
                qty=Decimal(1),
                fee=Decimal("3.7"),
                realized_pnl=Decimal(2000),
                traded_at=None,
            )
        ]
        found = recompute(
            trade(status=TradeStatus.OPEN),
            [
                order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000", order_id=1),
                order(OrderPurpose.TP, amount="1", filled="1", order_id=2),
            ],
            fills,
        )
        assert found.realized_pnl == Decimal(2000)
        assert found.fees_paid == Decimal("3.7")

    def test_an_entry_fill_of_zero_does_not_erase_the_closing_pnl(self) -> None:
        """MT5 reports an entry deal with profit 0 and a close deal with the
        money. A sweep that received only the entry execution must not replace
        the closing order rows' P&L with that zero."""
        fills = [
            Fill(
                exchange_account_id=1,
                exchange_trade_id="entry-deal",
                symbol=SYMBOL,
                price=Decimal(72_000),
                qty=Decimal(1),
                fee=Decimal(0),
                realized_pnl=Decimal(0),
                traded_at=None,
            )
        ]
        closing = order(OrderPurpose.TP, amount="1", filled="1", price="74000", order_id=2)
        closing.fee = Decimal("3.7")
        found = recompute(
            trade(status=TradeStatus.OPEN),
            [
                order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000", order_id=1),
                closing,
            ],
            fills,
        )
        assert found.realized_pnl == Decimal(2000)
        assert found.fees_paid == Decimal("3.7")

    def test_without_fill_rows_the_order_rows_still_give_pnl_and_fees(self) -> None:
        """The ETH short closed on the client's demo account, 2026-09-13.

        BingX's trade stream does not echo our client order id, so no fill row
        was ever written, and the trade closed with a realized P&L of 0 and no
        fees -- while its order rows held every fill price, size and fee.
        These are those rows.
        """
        rows = [
            order(OrderPurpose.ENTRY, amount="13.213", filled="13.213", price="2515", order_id=1),
            order(OrderPurpose.TP, amount="6.606", filled="6.606", price="2497.52", order_id=2),
            order(OrderPurpose.TP, amount="3.964", filled="3.964", price="2481.52", order_id=3),
            order(OrderPurpose.CLOSE, amount="2.643", filled="2.643", price="2482.03", order_id=4),
        ]
        for row, fee in zip(rows, ("6.646139", "8.249309", "4.918373", "3.280003"), strict=True):
            row.fee = Decimal(fee)

        found = recompute(trade(side=Side.SHORT, status=TradeStatus.SCALING_OUT), rows)

        expected = (
            (Decimal(2515) - Decimal("2497.52")) * Decimal("6.606")
            + (Decimal(2515) - Decimal("2481.52")) * Decimal("3.964")
            + (Decimal(2515) - Decimal("2482.03")) * Decimal("2.643")
        )
        assert found.status is TradeStatus.CLOSED
        assert found.realized_pnl == expected
        assert found.realized_pnl > Decimal(290)
        assert found.fees_paid == Decimal("23.093824")

    def test_a_long_closed_below_entry_derives_a_loss(self) -> None:
        rows = [
            order(OrderPurpose.ENTRY, amount="0.5", filled="0.5", price="77305", order_id=1),
            order(OrderPurpose.SL, amount="0.5", filled="0.5", price="76550", order_id=2),
        ]
        found = recompute(trade(status=TradeStatus.OPEN), rows)
        assert found.realized_pnl == (Decimal(76550) - Decimal(77305)) * Decimal("0.5")

    def test_a_fill_with_no_reported_pnl_is_not_an_error(self) -> None:
        """A routine race at the venue: the trade record has not propagated yet.
        The Binance reference does ``+=`` on it and dies with a TypeError inside
        the handler that was supposed to record the close."""
        fills = [
            Fill(
                exchange_account_id=1,
                exchange_trade_id="t1",
                symbol=SYMBOL,
                price=Decimal(74_000),
                qty=Decimal(1),
                fee=None,
                realized_pnl=None,
                traded_at=None,
            )
        ]
        found = recompute(
            trade(), [order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000")], fills
        )
        assert found.realized_pnl == Decimal(0)
        assert found.fees_paid == Decimal(0)


class TestAdoptedPositions:
    """A position we did not open has no order rows to be recomputed from.

    Found on the demo account: the reconciler adopted a live 0.35 BTC position,
    and the first recomputation erased it -- `filled_qty` derived from entry
    orders that do not exist is zero, which makes `remaining_qty` nothing, the
    watchdog stop seeing it, and a close be refused as "already flat".
    """

    def test_the_quantity_survives_having_no_entry_orders(self) -> None:
        adopted = trade(status=TradeStatus.OPEN, filled_qty=Decimal("0.35"))
        found = recompute(adopted, [])
        assert found.filled_qty == Decimal("0.35")
        assert found.remaining_qty == Decimal("0.35")

    def test_a_close_against_an_adopted_position_still_computes(self) -> None:
        adopted = trade(status=TradeStatus.OPEN, filled_qty=Decimal("0.35"))
        found = recompute(
            adopted, [order(OrderPurpose.CLOSE, amount="0.35", filled="0.35", order_id=9)]
        )
        assert found.closed_qty == Decimal("0.35")
        assert found.status is TradeStatus.CLOSED
        assert found.exit_reason is ExitReason.MANUAL

    def test_a_trade_with_entry_orders_is_still_derived_from_them(self) -> None:
        """The exception is for the absence of rows, not a licence to trust a
        stale column when rows exist."""
        subject = trade(filled_qty=Decimal("99"))
        found = recompute(
            subject, [order(OrderPurpose.ENTRY, amount="1", filled="1", price="72000")]
        )
        assert found.filled_qty == Decimal(1)
