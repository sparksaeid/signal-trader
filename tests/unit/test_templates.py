"""A template has to be applicable, and it has to be *visibly* applicable.

Two failure modes, both silent, both caught here:

**A gate the API will not accept.** The templates carried ``max_entries`` while
``RiskProfileUpdate`` had no such field and ``ApiRequest`` sets
``extra="forbid"``, so tapping "apply template" would have filled the form and
then 422'd on save -- discovered by the client, on the VPS, rather than here.

**A gate no screen shows.** A template that quietly set the trailing ladder or
the symbol allow-list would move nine visible rows and a tenth invisible rule,
which makes the app responsible for a setting it cannot display. So the gate
names are checked against ``gates.ts`` as well: the Mini App's own list, read
from its source, the same technique ``miniapp/src/shared/i18n/keys.test.ts``
uses in the other direction.
"""

from __future__ import annotations

import pathlib
import re
from decimal import Decimal

import pytest

from src.api.schemas.config import RiskProfileUpdate
from src.db.models.risk_profile import RiskProfile
from src.domain.enums import EntryMode, VenueKind
from src.domain.templates import BY_CODE, CONSERVATIVE, TEMPLATES, seed_profile

#: `{ key: 'riskMode', field: 'risk_mode', kind: 'choice' }` -- the field name is
#: the profile column each row writes.
_GATE_FIELD = re.compile(r"field:\s*'([a-z_]+)'")

#: Meaningful only against an account size. A template that guessed at them would
#: hand a small account a cap it can never reach, or a large one a limit that
#: stops it on the first trade.
_MONEY_GATES = frozenset({"max_total_notional_usd", "daily_loss_usd_limit"})


@pytest.fixture(scope="module")
def gates_ts(repo_root: pathlib.Path) -> str:
    path = repo_root / "miniapp" / "src" / "features" / "settings" / "gates.ts"
    assert path.is_file(), f"the gates sheet moved: {path}"
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def screen_gates(gates_ts: str) -> frozenset[str]:
    found = frozenset(_GATE_FIELD.findall(gates_ts))
    # Without this the regex could stop matching -- a reformat, a rename -- and
    # every test below would pass against an empty set forever.
    assert len(found) >= 10, f"the gate scan found only {sorted(found)}"
    return found


class TestTheTemplatesAreApplicable:
    @pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: t.code)
    def test_every_gate_is_a_field_the_api_accepts(self, template: object) -> None:
        """The 422 this guard exists to prevent.

        ``extra="forbid"`` means an unknown key is a refusal, not an ignored
        field -- deliberately, because a silently dropped setting is one the
        owner believes they changed. That makes an unaccepted template gate a
        save that always fails.
        """
        accepted = set(RiskProfileUpdate.model_fields)
        unknown = sorted(set(template.gates) - accepted)  # type: ignore[attr-defined]
        assert not unknown, f"PATCH /risk-profiles would refuse: {unknown}"

    @pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: t.code)
    def test_it_round_trips_through_the_patch_schema(self, template: object) -> None:
        # Not just the names: the bounds too. `max_entries` is 1..10 on the
        # model, and a template outside that would fail at the database.
        patch = RiskProfileUpdate.model_validate(template.gates)  # type: ignore[attr-defined]
        assert patch.model_dump(exclude_unset=True).keys() == template.gates.keys()  # type: ignore[attr-defined]

    @pytest.mark.parametrize("template", TEMPLATES, ids=lambda t: t.code)
    def test_every_gate_has_a_row_on_the_screen(
        self, template: object, screen_gates: frozenset[str]
    ) -> None:
        """Applying a template must not change a rule the owner cannot see."""
        hidden = sorted(set(template.gates) - screen_gates)  # type: ignore[attr-defined]
        assert not hidden, f"set by the template, drawn by no row: {hidden}"

    def test_the_templates_cover_every_row_but_the_money_ones(
        self, screen_gates: frozenset[str]
    ) -> None:
        """The other direction, and the one that goes quiet.

        A gate added to the sheet but not to the templates leaves "apply
        template" partially applied -- the owner gets a posture with one rule
        still set to whatever it was, which is the sort of thing nobody notices
        until a trade is sized by it.
        """
        for template in TEMPLATES:
            missed = sorted(screen_gates - set(template.gates) - _MONEY_GATES)
            assert not missed, f"{template.code} leaves these rows untouched: {missed}"

    def test_ladders_and_entry_counts_travel_together(self) -> None:
        """ "Ladder" with one entry allowed is not a ladder.

        The planner truncates a signal's entries to ``max_entries``, so the
        combination places exactly the single order ``first_only`` would have
        placed -- while the screen says the profile ladders in.
        """
        for template in TEMPLATES:
            if template.gates.get("entry_mode") and "ladder" in str(template.gates["entry_mode"]):
                assert int(template.gates["max_entries"]) > 1, template.code

    def test_both_venues_have_a_starting_point(self) -> None:
        """A broker account with no broker posture would fall back on crypto numbers."""
        venues = {template.venue for template in TEMPLATES}
        assert venues == set(VenueKind)

    def test_a_broker_posture_does_not_pretend_to_ladder(self) -> None:
        """MT5 v1 holds one attached target per position; a ladder posture is a lie."""
        for template in TEMPLATES:
            if template.venue is VenueKind.MT5:
                assert template.gates["entry_mode"] == EntryMode.FIRST_ONLY, template.code
                assert template.gates["max_entries"] == 1, template.code

    def test_the_codes_are_unique_and_indexed(self) -> None:
        assert len(BY_CODE) == len(TEMPLATES)
        assert all(BY_CODE[t.code] is t for t in TEMPLATES)

    def test_both_languages_are_filled_in(self) -> None:
        # A blank note under a template name is a template nobody can choose
        # between. Persian is the owner's language; English is Saeid's.
        for template in TEMPLATES:
            assert all(
                text.strip()
                for text in (template.fa, template.en, template.fa_note, template.en_note)
            ), template.code


class TestTheSeededProfile:
    """The one row a fresh database gets, checked against the CHECKs.

    These constraints live in Postgres, so a violation is an ``IntegrityError``
    during ``scripts/seed.py`` -- on a client's first install, with no useful
    message. Cheaper to assert them here.
    """

    @pytest.fixture(scope="class")
    def row(self) -> dict:
        return seed_profile(CONSERVATIVE)

    def test_it_is_the_default(self, row: dict) -> None:
        # The Mini App edits `profiles.find(is_default)` and nothing else. A
        # seed that produced a non-default profile would produce a settings
        # screen with no rules on it.
        assert row["is_default"] is True

    def test_it_constructs(self, row: dict) -> None:
        # Catches a key that is not a column at all -- a typo'd gate name would
        # otherwise reach `RiskProfile(**spec)` in the seed script.
        assert RiskProfile(**row) is not None

    def test_the_allocation_matches_the_entry_count(self, row: dict) -> None:
        assert len(row["entry_allocation"]) == row["max_entries"]
        assert sum(row["entry_allocation"]) == Decimal(100)

    def test_the_ceiling_clears_the_setting(self, row: dict) -> None:
        assert row["max_leverage"] >= row["leverage"]

    def test_leverage_is_not_left_at_one(self, row: dict) -> None:
        # A profile sitting at leverage 1 under a ceiling of 10 reads as
        # "leverage is off" to anyone looking at the row, which is not what a
        # conservative posture means.
        assert row["leverage"] > 1

    def test_it_carries_the_trailing_rules(self, row: dict) -> None:
        # The client-approved behaviour from the MT5 project: SL to entry on
        # TP1. The column is NOT NULL, so an empty seed silently means "no
        # trailing" rather than "not configured".
        assert row["trailing_rules"]
