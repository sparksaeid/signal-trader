"""Every variable in ``.env.example`` is one ``Settings`` actually reads.

This exists because of a bug that hid for nine phases and cost an afternoon in
phase 7. ``Settings`` uses ``env_nested_delimiter="__"``, so a field on a nested
model is set by ``DATABASE__URL``. ``.env`` and ``.env.example`` both said
``DATABASE_URL``, with one underscore, which ``extra="ignore"`` silently drops.

Nothing complained, because the value in the file happened to equal the default
in the model. The day it stopped matching -- a database on a different host --
the setting simply had no effect, and the symptom was a twenty-one second delay
on every connection with nothing in any log to explain it.

A documented variable that does nothing is worse than an undocumented one: it is
a lie that reads like a fact. So the check is mechanical.
"""

from __future__ import annotations

import pathlib
import re

import pytest
from pydantic import BaseModel

from src.config.settings import Settings

pytestmark = pytest.mark.unit

ENV_EXAMPLE = pathlib.Path(__file__).resolve().parents[2] / ".env.example"

#: ``KEY=value``, ignoring comments and blank lines.
_ASSIGNMENT = re.compile(r"^\s*([A-Za-z][A-Za-z0-9_]*)\s*=")


def _documented_keys() -> list[str]:
    lines = ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    return [match.group(1) for line in lines if (match := _ASSIGNMENT.match(line))]


def _accepted_names(model: type[BaseModel], prefix: str = "") -> set[str]:
    """Every environment variable name this model would actually consume."""
    names: set[str] = set()
    for name, field in model.model_fields.items():
        annotation = field.annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            names |= _accepted_names(annotation, prefix=f"{prefix}{name.upper()}__")
        else:
            names.add(f"{prefix}{name.upper()}")
    return names


def test_the_example_file_is_not_empty() -> None:
    """A guard on the guard: a parser bug here would make everything below pass."""
    assert len(_documented_keys()) > 20


@pytest.mark.parametrize("key", _documented_keys())
def test_every_documented_variable_is_one_settings_reads(key: str) -> None:
    accepted = _accepted_names(Settings)
    assert key in accepted, (
        f"{key} appears in .env.example but Settings ignores it. "
        "Nested fields need the double-underscore form, e.g. DATABASE__URL."
    )


def test_the_nested_models_are_documented_with_double_underscores() -> None:
    """The specific shape of the bug, stated directly.

    Named separately from the parametrised check because this is the mistake a
    person actually makes -- writing the variable the way it reads in English.
    """
    documented = set(_documented_keys())
    for name, field in Settings.model_fields.items():
        annotation = field.annotation
        if not (isinstance(annotation, type) and issubclass(annotation, BaseModel)):
            continue
        wrong = {
            f"{name.upper()}_{sub.upper()}"
            for sub in annotation.model_fields
            # A single-underscore name is only ambiguous when the nested field
            # name does not itself start with an underscore-joined word that
            # would collide with a real flat setting.
        }
        assert not (documented & wrong), (
            f"{documented & wrong} use one underscore; {name} is a nested model "
            f"and needs {name.upper()}__<FIELD>."
        )
