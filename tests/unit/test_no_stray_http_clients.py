"""Architectural guard: only ``src.net`` may construct an HTTP client.

In the reference projects the proxy was configured in four places, applied in
two, and entirely absent for the LLM -- the one dependency most likely to be
censored. Funnelling every client through one factory fixes that; this test is
what keeps it fixed.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

pytestmark = pytest.mark.unit

SRC = pathlib.Path(__file__).resolve().parents[2] / "src"
ALLOWED = {SRC / "net" / "http.py"}

BANNED = {
    ("httpx", "AsyncClient"),
    ("httpx", "Client"),
    ("aiohttp", "ClientSession"),
    ("requests", "Session"),
}


def _violations(path: pathlib.Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and (func.value.id, func.attr) in BANNED
        ):
            found.append(f"{path}:{node.lineno} {func.value.id}.{func.attr}()")
    return found


def test_only_sst_net_constructs_http_clients() -> None:
    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        if path in ALLOWED:
            continue
        offenders.extend(_violations(path))
    assert not offenders, (
        "HTTP clients must be built by src.net.http so the proxy can never be "
        "forgotten. Offenders:\n  " + "\n  ".join(offenders)
    )
