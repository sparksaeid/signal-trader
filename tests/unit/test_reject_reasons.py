"""Why a message never became a signal, and whether the owner can read it.

This vocabulary existed before :mod:`src.parsing.reasons` did -- as bare string
literals at thirteen call sites, written to ``parsed_signal.reject_reason``, and
rendered by nothing. What the owner saw instead was a card with no numbers on
it, and the only component on that card with an opinion about missing numbers
was the chart, which concluded the geometry was invalid. So a model outage
reported itself as "your signal is malformed", on every card.

These tests hold the two properties that keep that from happening again: every
refusal has words, and no refusal can be raised without them.
"""

from __future__ import annotations

import pathlib
import re

import pytest

from src.domain.enums import Language
from src.parsing import reasons
from src.parsing.reasons import LABELS, OURS, RejectCode

pytestmark = pytest.mark.unit

SOURCE = pathlib.Path(__file__).resolve().parents[2] / "src" / "parsing"

#: A rejection raised with a bare string instead of a member of the enum.
#:
#: The literal is what the whole module replaces: a code with no entry in
#: :data:`LABELS` reaches the Mini App as its own machine name, in the middle of
#: a Persian screen, which is the failure this catalogue exists to prevent.
_LITERAL = re.compile(r"(?:Rejection|with_rejection)\(\s*\"[a-z_]+\"")


def test_every_code_has_words_in_both_languages() -> None:
    for code in RejectCode:
        assert code in LABELS, f"{code.value} has no label"
        words = LABELS[code]
        assert words[Language.FA] and words[Language.EN]
        assert words[Language.FA] != words[Language.EN], f"{code.value} is untranslated"


def test_no_label_exists_for_a_code_that_does_not() -> None:
    """The other direction. A stale label is a rename nobody finished."""
    assert set(LABELS) == set(RejectCode)


def test_no_rejection_is_raised_with_a_bare_string() -> None:
    """The guard that makes the enum load-bearing rather than decorative.

    ``Rejection.code`` is typed ``str`` -- it has to be, because a StrEnum is
    one -- so nothing in the type system stops the next refusal from being
    spelled as a literal and arriving on the owner's screen as ``llm_timeout``.
    """
    offenders: list[str] = []
    for path in sorted(SOURCE.rglob("*.py")):
        # Whole-file, not line by line: the formatter wraps these calls, and a
        # per-line scan would miss every rejection long enough to be split --
        # which is most of them, and all of the ones in `validate`.
        text = path.read_text(encoding="utf-8")
        for match in _LITERAL.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            offenders.append(f"{path.name}:{line}: {match.group(0)}")
    assert not offenders, "use a RejectCode member, not a string:\n" + "\n".join(offenders)


def test_the_bots_half_is_the_half_that_ran_no_model() -> None:
    """`OURS` decides whether the owner is told to fix their message.

    Every member of it means the pipeline stopped before the model answered, so
    the message was never read and there is nothing in it to correct. Getting
    this partition wrong is not cosmetic: it is the difference between "the
    model is unreachable" and "your stop is on the wrong side".
    """
    assert {
        RejectCode.PREFILTERED,
        RejectCode.NO_MODEL,
        RejectCode.BUDGET_EXHAUSTED,
        RejectCode.LLM_REFUSED,
        RejectCode.LLM_UNAVAILABLE,
    } == OURS
    for code in RejectCode:
        if code in OURS:
            continue
        # Everything else is a judgement about numbers the model returned, which
        # means there were numbers, which means the message was read.
        assert code.value not in {"prefiltered", "no_model"}


def test_a_rejected_parse_reaches_the_signal_row_as_a_code_the_catalogue_knows() -> None:
    """The round trip, end to end and without a database.

    ``ParseWorker._reject_reason`` truncates to 128 characters for the column,
    and a StrEnum sliced that way is a plain ``str``. That is the value the
    signals endpoint serves and the Mini App looks up, so it has to still match
    a catalogue key.
    """
    from src.parsing.models import Extraction, Rejection
    from src.parsing.worker import ParseWorker

    found = Extraction(rejection=Rejection(RejectCode.LLM_UNAVAILABLE, "every provider failed"))
    stored = ParseWorker._reject_reason(found)

    assert stored == "llm_unavailable"
    assert RejectCode(stored) in reasons.LABELS
