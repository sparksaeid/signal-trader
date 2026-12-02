"""Architectural guard: owner-scoped repositories must not build raw queries.

One reference project shipped six P&L queries with no user filter, so every user
saw every other user's trading results. The fix is not "remember to filter" -- it
is that the filter lives in one place, `OwnerScopedRepository.scoped()`, and this
test fails the build if a repository reaches around it.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

pytestmark = pytest.mark.unit

REPOS = pathlib.Path(__file__).resolve().parents[2] / "src" / "db" / "repositories"
BASE = REPOS / "base.py"

#: Repositories over tables that have no ``owner_id`` at all. Market metadata
#: belongs to the venue and idempotency keys are already unguessable, so scoping
#: them would be meaningless -- but the list is explicit so adding to it is a
#: deliberate act rather than an oversight.
UNSCOPED_CLASSES = {
    "OwnerRepository",  # this is where an owner comes from
    "SystemStateRepository",  # one global row
    "IdempotencyRepository",
    "SignalTargetRepository",  # reachable only through its parent signal
}


def _module_files() -> list[pathlib.Path]:
    return [p for p in sorted(REPOS.glob("*.py")) if p.name not in {"__init__.py", "base.py"}]


def test_there_are_repository_modules_to_check() -> None:
    """A guard that silently checks nothing is worse than no guard."""
    assert _module_files(), "no repository modules found -- has the layout moved?"


def test_only_the_base_class_builds_owner_filtered_selects() -> None:
    """`select(...)` inside an owner-scoped repository bypasses `scoped()`.

    Selecting a *child* table (targets of a signal already fetched, legs of a
    trade already fetched) is fine and common, so this checks the class the call
    sits in rather than banning `select` outright: an owner-scoped class must
    reach the owner's rows through `scoped()`.
    """
    offenders: list[str] = []

    for path in _module_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            if node.name in UNSCOPED_CLASSES:
                continue
            if not any(
                isinstance(base, ast.Name) and base.id == "OwnerScopedRepository"
                for base in node.bases
            ):
                continue

            for method in node.body:
                if not isinstance(method, ast.FunctionDef | ast.AsyncFunctionDef):
                    continue
                uses_scoped = any(
                    isinstance(inner, ast.Attribute) and inner.attr in {"scoped", "scoped_on"}
                    for inner in ast.walk(method)
                )
                for inner in ast.walk(method):
                    is_select = (
                        isinstance(inner, ast.Call)
                        and isinstance(inner.func, ast.Name)
                        and inner.func.id == "select"
                    )
                    if not is_select:
                        continue
                    # A bare select() is only acceptable alongside a scoped()
                    # call in the same method (a scoped parent, a child lookup).
                    if not uses_scoped and not _selects_a_child_table(inner):
                        offenders.append(f"{path.name}:{inner.lineno} {node.name}.{method.name}")

    assert not offenders, (
        "owner-scoped repositories must query through OwnerScopedRepository.scoped(); "
        "a raw select() risks returning another owner's rows. Offenders:\n  "
        + "\n  ".join(offenders)
    )


#: Tables with no ``owner_id`` column, reachable only via an already-scoped parent.
CHILD_MODELS = {"SignalTarget", "PositionLeg"}


def _selects_a_child_table(call: ast.Call) -> bool:
    return any(isinstance(arg, ast.Name) and arg.id in CHILD_MODELS for arg in call.args)


def test_every_scoped_repository_declares_its_model() -> None:
    """`scoped()` filters on `cls.model`; a repository without one would raise
    at runtime, on the first query, in production."""
    missing: list[str] = []
    for path in _module_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            if not any(
                isinstance(base, ast.Name) and base.id == "OwnerScopedRepository"
                for base in node.bases
            ):
                continue
            declares = any(
                isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
                and stmt.target.id == "model"
                for stmt in node.body
            )
            if not declares:
                missing.append(f"{path.name}:{node.lineno} {node.name}")

    assert not missing, "OwnerScopedRepository subclasses must set `model`:\n  " + "\n  ".join(
        missing
    )


def test_the_base_class_still_applies_the_owner_filter() -> None:
    """The one place the filter lives. If this changes shape, the guard above
    is checking something that no longer protects anything."""
    source = BASE.read_text(encoding="utf-8")
    assert "model.owner_id == self.owner_id" in source
    assert "def scoped_on" in source
