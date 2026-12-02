"""The gates sheet's controls against the rules the server will actually accept.

A stepper is a promise. Its range says "any number in here is a setting you may
have", and if the server's bound is tighter than the control's, the owner can
dial to a value, tap save, and be refused -- on a phone, in Persian, by a
validation error naming a field. The control has to be the narrower of the two.

The two lists live in different languages and neither imports the other, which is
exactly the shape that drifts: ``RiskProfileUpdate`` declares the bounds,
``gates.ts`` draws them, and nothing has ever compared them. So this reads the
client's own source -- the technique ``miniapp/src/shared/i18n/keys.test.ts``
already uses -- and holds the pair together.

**What this cannot check.** Interpolated or computed bounds, and the copy. Those
are covered by rendering the sheet in ``settings.test.tsx``.
"""

from __future__ import annotations

import pathlib
import re
import typing
from decimal import Decimal

import annotated_types as at
import pytest

from src.api.routers.meta import CATALOGUE
from src.api.schemas.config import RiskProfileUpdate

# --------------------------------------------------------------- reading gates.ts


def _blocks(source: str, array: str) -> list[str]:
    """Each top-level ``{...}`` inside ``export const <array> = [ ... ]``.

    Brace-matched rather than split on commas: a gate's own object contains
    commas, and one entry spans six lines.
    """
    start = source.index(f"export const {array}")
    # `= [`, not the first `[`: the declaration reads
    # `export const GATES: readonly GateSpec[] = [`, and the type's empty
    # brackets come first -- landing on those found a list of nothing, which the
    # fixture's own count assertion is what caught.
    start = source.index("= [", start) + 2
    depth, found, current = 0, [], []
    for char in source[start:]:
        if char == "{":
            depth += 1
        if depth:
            current.append(char)
        if char == "}":
            depth -= 1
            if depth == 0:
                found.append("".join(current))
                current = []
        if char == "]" and depth == 0:
            break
    return found


def _prop(block: str, name: str) -> str | None:
    match = re.search(rf"\b{name}:\s*('([^']*)'|[\w.]+)", block)
    if match is None:
        return None
    return match.group(2) if match.group(2) is not None else match.group(1)


class Gate(typing.NamedTuple):
    key: str
    field: str
    kind: str
    table: str | None
    low: Decimal | None
    high: Decimal | None
    nullable: bool


def _number(raw: str | None) -> Decimal | None:
    # `1_000_000` is a JavaScript numeric separator, not a Python one by accident.
    return None if raw is None else Decimal(raw.replace("_", ""))


@pytest.fixture(scope="module")
def gates(repo_root: pathlib.Path) -> list[Gate]:
    path = repo_root / "miniapp" / "src" / "features" / "settings" / "gates.ts"
    source = path.read_text(encoding="utf-8")

    found = [
        Gate(
            key=str(_prop(block, "key")),
            field=str(_prop(block, "field")),
            kind=str(_prop(block, "kind")),
            table=_prop(block, "table"),
            low=_number(_prop(block, "min")),
            high=_number(_prop(block, "max")),
            nullable="nullable: true" in block,
        )
        for block in _blocks(source, "GATES")
    ]
    # A parser that quietly matched nothing would make every test below pass
    # forever, which is the most comfortable way for a guard like this to die.
    assert len(found) >= 12, f"the gate scan found {len(found)}: {[g.key for g in found]}"
    assert all(gate.field != "None" for gate in found), found
    return found


# ------------------------------------------------------- reading the server's bounds


def _constraints(field: str) -> dict[str, Decimal]:
    """``ge``/``gt``/``le``/``lt`` for one ``RiskProfileUpdate`` field.

    The constraints sit inside the ``Annotated[...]`` arm of an optional union,
    not on the ``FieldInfo`` -- ``model_fields[name].metadata`` is empty for
    every one of these, which is worth writing down because it looks like the
    obvious place and returns nothing.
    """
    info = RiskProfileUpdate.model_fields[field]
    found: dict[str, Decimal] = {}
    for arm in typing.get_args(info.annotation):
        if typing.get_origin(arm) is None:
            continue
        for piece in typing.get_args(arm)[1:]:
            for meta in getattr(piece, "metadata", []):
                if isinstance(meta, at.Ge):
                    found["ge"] = Decimal(str(meta.ge))
                elif isinstance(meta, at.Gt):
                    found["gt"] = Decimal(str(meta.gt))
                elif isinstance(meta, at.Le):
                    found["le"] = Decimal(str(meta.le))
                elif isinstance(meta, at.Lt):
                    found["lt"] = Decimal(str(meta.lt))
    return found


# ----------------------------------------------------------------------- the tests


class TestEveryGateReachesTheServer:
    def test_each_one_is_a_field_the_patch_accepts(self, gates: list[Gate]) -> None:
        """``extra="forbid"``, so a stray field is a refusal rather than a no-op."""
        accepted = set(RiskProfileUpdate.model_fields)
        unknown = sorted({gate.field for gate in gates} - accepted)
        assert not unknown, f"drawn by the sheet, refused by the API: {unknown}"

    def test_a_choice_names_a_table_the_catalogue_serves(self, gates: list[Gate]) -> None:
        """The chip group renders whatever ``/meta/enums`` returns for its table.

        A table name with no entry in the catalogue renders an empty row: a rule
        with a label, a hint, and no way to set it.
        """
        for gate in gates:
            if gate.kind != "choice":
                continue
            assert gate.table in CATALOGUE.enums, f"{gate.key} asks for enums.{gate.table}"
            assert CATALOGUE.enums[str(gate.table)], f"enums.{gate.table} is empty"

    def test_every_offered_choice_is_one_the_server_takes(self, gates: list[Gate]) -> None:
        """The chips are drawn from the catalogue, so the catalogue's values are
        the ones the owner can pick. If the field's own enum is narrower, one of
        those chips is a 422 with no warning on it."""
        for gate in gates:
            if gate.kind != "choice":
                continue
            offered = {value.value for value in CATALOGUE.enums[str(gate.table)]}
            accepted = {
                member.value
                for arm in typing.get_args(RiskProfileUpdate.model_fields[gate.field].annotation)
                for member in getattr(arm, "__members__", {}).values()
            }
            assert offered <= accepted, (
                f"{gate.key} offers {sorted(offered - accepted)}, which PATCH refuses"
            )


class TestTheControlIsNeverWiderThanTheRule:
    def test_the_ceiling_is_reachable_and_not_exceeded(self, gates: list[Gate]) -> None:
        for gate in gates:
            if gate.kind != "number" or gate.high is None:
                continue
            bounds = _constraints(gate.field)
            if "le" in bounds:
                assert gate.high <= bounds["le"], (
                    f"{gate.key} dials to {gate.high}, the server accepts at most {bounds['le']}"
                )
            if "lt" in bounds:
                assert gate.high < bounds["lt"], gate.key

    def test_the_floor_is_a_value_the_server_will_take(self, gates: list[Gate]) -> None:
        for gate in gates:
            if gate.kind != "number" or gate.low is None:
                continue
            # A nullable gate's floor is zero *meaning* absent -- the client
            # converts it to `null` on the way out, which is why it is allowed
            # to sit below a `gt=0`. `patchFor` is where that happens.
            if gate.nullable:
                assert gate.low == 0, f"{gate.key} is nullable, so its floor must be the zero"
                continue

            bounds = _constraints(gate.field)
            if "ge" in bounds:
                assert gate.low >= bounds["ge"], (
                    f"{gate.key} dials down to {gate.low}, the server requires {bounds['ge']}"
                )
            if "gt" in bounds:
                assert gate.low > bounds["gt"], (
                    f"{gate.key} dials down to {gate.low}, the server requires more than "
                    f"{bounds['gt']}"
                )

    def test_the_risk_value_shapes_all_stay_inside_the_rule(self, repo_root: pathlib.Path) -> None:
        """``riskPerTrade`` has four ranges, one per risk mode.

        One column means four things -- a percentage of equity, a USDT budget, a
        quantity of the coin, a margin amount -- and the screen showed `%` for
        all four until it was fixed. The ranges moved with the labels, and every
        one of them still has to be a number the server will store.
        """
        source = (repo_root / "miniapp" / "src" / "features" / "settings" / "gates.ts").read_text(
            encoding="utf-8"
        )
        shape = source[
            source.index("export function riskValueShape") : source.index("export const GATES")
        ]

        lows = [Decimal(raw.replace("_", "")) for raw in re.findall(r"min:\s*([\d_.]+)", shape)]
        highs = [Decimal(raw.replace("_", "")) for raw in re.findall(r"max:\s*([\d_.]+)", shape)]
        assert len(lows) == len(highs) >= 4, f"found {len(lows)} risk-value ranges"

        gt = _constraints("risk_value")["gt"]
        for low, high in zip(lows, highs, strict=True):
            assert low > gt, f"a risk-per-trade floor of {low} is not more than {gt}"
            assert low < high
