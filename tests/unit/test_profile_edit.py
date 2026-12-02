"""The two invariants that span a pair of columns, and the edits that break them.

``risk_profile`` has CHECKs the API had no opinion about:

* ``max_leverage >= leverage``
* ``array_length(entry_allocation, 1) = max_entries``

Both are reachable from the gates sheet, and both surfaced identically -- an
``IntegrityError`` escaping the request as a 500, on the screen whose whole job
is to make the rules feel safe to touch. The seeded profile runs at leverage 3,
so dragging the leverage *ceiling* to 2 was one tap away.

These are pure functions over plain values, so the tests are too: no session, no
container, no fixtures.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.domain.profile_edit import companion_changes, entry_split


class TestEntrySplit:
    @pytest.mark.parametrize("count", range(1, 11))
    def test_sums_to_exactly_one_hundred(self, count: int) -> None:
        """Exactly, not nearly.

        ``sst_num_sum(entry_allocation) = 100`` is a CHECK. A split that comes
        to 99.999999 after the column rounds to six places is a write that
        fails, and it fails at the moment the owner taps save.
        """
        assert sum(entry_split(count)) == Decimal(100)

    @pytest.mark.parametrize("count", range(1, 11))
    def test_has_one_share_per_entry(self, count: int) -> None:
        # The other half of the CHECK, and the reason this function exists.
        assert len(entry_split(count)) == count

    @pytest.mark.parametrize("count", range(1, 11))
    def test_fits_the_column_precision(self, count: int) -> None:
        # `Pct` is Numeric(9, 6). A share with more places is rounded on write,
        # and rounding is what breaks the sum above.
        assert all(-share.as_tuple().exponent <= 6 for share in entry_split(count))

    def test_a_single_entry_takes_everything(self) -> None:
        assert entry_split(1) == [Decimal(100)]

    def test_is_front_weighted(self) -> None:
        """The first entry is the one certain to fill, so it carries the most.

        A ladder is built into a move that may not come back. An even split
        would put the same size on the price furthest from the market.
        """
        shares = entry_split(4)
        assert shares == sorted(shares, reverse=True)
        assert shares[0] > shares[-1]

    def test_four_entries_are_the_hand_written_ladder(self) -> None:
        # 40/30/20/10 is what a person writing this by hand would have used,
        # which is the point of the weighting: it is not a new convention.
        assert entry_split(4) == [Decimal(40), Decimal(30), Decimal(20), Decimal(10)]

    def test_refuses_an_empty_ladder(self) -> None:
        # Not a silent [] -- that violates the length CHECK on the way in and
        # would be diagnosed at the database rather than here.
        with pytest.raises(ValueError, match="at least one entry"):
            entry_split(0)


class TestCompanionChanges:
    def test_an_ordinary_edit_needs_nothing(self) -> None:
        """The common case adds nothing to the audit record.

        Most edits are already consistent, and a repair that fired on every save
        would put a `leverage` line in the history of a change that did not
        touch leverage.
        """
        current = {"leverage": 3, "max_leverage": 10, "entry_allocation": [Decimal(100)]}
        assert companion_changes(current, {"max_open_positions": 5}) == {}

    def test_lowering_the_ceiling_brings_the_setting_down(self) -> None:
        # The reported path: the seeded profile is leverage 3 under a ceiling of
        # 10, and the stepper's floor is 1.
        current = {"leverage": 3, "max_leverage": 10, "entry_allocation": [Decimal(100)]}
        assert companion_changes(current, {"max_leverage": 2}) == {"leverage": 2}

    def test_a_ceiling_that_still_clears_the_setting_is_left_alone(self) -> None:
        current = {"leverage": 3, "max_leverage": 10, "entry_allocation": [Decimal(100)]}
        assert companion_changes(current, {"max_leverage": 3}) == {}

    def test_raising_the_ceiling_never_moves_the_setting(self) -> None:
        # Widening a limit is not permission to start using it.
        current = {"leverage": 3, "max_leverage": 10, "entry_allocation": [Decimal(100)]}
        assert companion_changes(current, {"max_leverage": 50}) == {}

    def test_more_entries_gets_a_matching_allocation(self) -> None:
        current = {"leverage": 3, "max_leverage": 10, "entry_allocation": [Decimal(100)]}
        extra = companion_changes(current, {"max_entries": 3})
        assert len(extra["entry_allocation"]) == 3
        assert sum(extra["entry_allocation"]) == Decimal(100)

    def test_fewer_entries_gets_a_matching_allocation(self) -> None:
        current = {
            "leverage": 3,
            "max_leverage": 10,
            "entry_allocation": [Decimal(50), Decimal(30), Decimal(20)],
        }
        assert companion_changes(current, {"max_entries": 1}) == {
            "entry_allocation": [Decimal(100)]
        }

    def test_the_same_number_of_entries_leaves_the_allocation_alone(self) -> None:
        """An owner's hand-tuned 60/25/15 is not this function's to normalise.

        `max_entries` arriving unchanged in a patch is ordinary -- the client
        sends the whole gates form -- and rewriting a valid allocation because
        of it would silently undo a deliberate split.
        """
        current = {
            "leverage": 3,
            "max_leverage": 10,
            "entry_allocation": [Decimal(60), Decimal(25), Decimal(15)],
        }
        assert companion_changes(current, {"max_entries": 3}) == {}

    def test_an_already_broken_allocation_is_not_this_edits_to_fix(self) -> None:
        # `max_entries` absent from the patch means the owner did not touch it.
        # Rewriting the allocation anyway would make an unrelated save the thing
        # that changed how their risk is split.
        current = {
            "leverage": 3,
            "max_leverage": 10,
            "entry_allocation": [Decimal(100)],  # inconsistent with a max_entries of 3
        }
        assert companion_changes(current, {"daily_sl_limit": 4}) == {}

    def test_both_repairs_can_fire_at_once(self) -> None:
        # Applying a template changes several gates in one patch, which is
        # exactly when two invariants can break together.
        current = {"leverage": 10, "max_leverage": 25, "entry_allocation": [Decimal(100)]}
        extra = companion_changes(current, {"max_leverage": 5, "max_entries": 2})
        assert extra["leverage"] == 5
        assert len(extra["entry_allocation"]) == 2

    def test_a_patch_carrying_both_leverage_fields_ends_consistent(self) -> None:
        """The ceiling wins, because the ceiling is the constraint.

        A client sending leverage 8 under a ceiling of 5 is sending a violation.
        Repairing it costs the owner the difference between 8 and 5; refusing it
        costs them a 500 on a save they will simply retry.
        """
        current = {"leverage": 3, "max_leverage": 10, "entry_allocation": [Decimal(100)]}
        extra = companion_changes(current, {"leverage": 8, "max_leverage": 5})
        assert extra == {"leverage": 5}


class TestRiskStaysUnderItsCeiling:
    """The client set 11% risk per trade under a 3% ceiling the screen did not
    show, and every signal on that channel was refused (2026-09-14)."""

    def test_raising_the_risk_raises_the_ceiling(self) -> None:
        extra = companion_changes(
            {"risk_mode": "percent_balance", "risk_value": Decimal(1), "max_risk_pct": Decimal(3)},
            {"risk_value": Decimal(11)},
        )
        assert extra == {"max_risk_pct": Decimal(11)}

    def test_lowering_the_ceiling_lowers_the_risk(self) -> None:
        extra = companion_changes(
            {"risk_mode": "percent_balance", "risk_value": Decimal(5), "max_risk_pct": Decimal(6)},
            {"max_risk_pct": Decimal(2)},
        )
        assert extra == {"risk_value": Decimal(2)}

    def test_a_fixed_amount_is_not_a_percentage(self) -> None:
        extra = companion_changes(
            {"risk_mode": "fixed_usd", "risk_value": Decimal(1), "max_risk_pct": Decimal(3)},
            {"risk_value": Decimal(50)},
        )
        assert extra == {}

    def test_a_consistent_edit_needs_nothing(self) -> None:
        extra = companion_changes(
            {"risk_mode": "percent_balance", "risk_value": Decimal(1), "max_risk_pct": Decimal(3)},
            {"risk_value": Decimal(2)},
        )
        assert extra == {}
