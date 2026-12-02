"""The sentence the owner reads when a button is refused.

Every refusal from the positions tab used to arrive as "this conflicts with the
current state" -- true, and no help. Pressing "move stop to break-even" on the
client's demo account on 2026-09-13 produced exactly that, while the log said
why in English.
"""

from __future__ import annotations

import pytest

from src.api.routers.trades import _refusal
from src.domain.enums import Language

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "detail",
    [
        "the position is already flat",
        "the position is flat",
        "a long stop at 77305 is on the wrong side of 77400 and would fire immediately",
        "nothing has filled yet, so there is no entry to be even with",
        "something has filled -- close it instead of cancelling it",
        "the venue would not cancel it",
        "the account has no started adapter",
        "already expired",
    ],
)
def test_every_refusal_a_button_can_hit_has_both_languages(detail: str) -> None:
    messages = _refusal(detail)
    assert messages is not None
    assert messages[Language.FA] and messages[Language.EN]
    # No log text leaks into the Persian sentence.
    assert detail not in messages[Language.FA]


def test_an_unknown_refusal_falls_back_to_the_generic_sentence() -> None:
    assert _refusal("ccxt said something nobody anticipated") is None
