"""Every code the owner can see has a sentence in both languages.

The failure this prevents is small and embarrassing: a new exit reason ships,
nobody writes its Persian label, and the owner's phone reports that their
position closed for reason ``trailing_sl``. The fallback in
:func:`src.notifications.labels.label` keeps that from being a crash; this file
keeps it from being shipped.
"""

from __future__ import annotations

import pytest

from src.domain.enums import (
    ChannelMode,
    Environment,
    ExitReason,
    HealthStatus,
    Language,
    Side,
    TradeStatus,
)
from src.notifications import labels

pytestmark = pytest.mark.unit

TABLES = [
    (labels.SIDE, Side),
    (labels.EXIT_REASON, ExitReason),
    (labels.TRADE_STATUS, TradeStatus),
    (labels.CHANNEL_MODE, ChannelMode),
    (labels.ENVIRONMENT, Environment),
    (labels.HEALTH, HealthStatus),
]


@pytest.mark.parametrize(("table", "enum"), TABLES, ids=lambda arg: getattr(arg, "__name__", ""))
def test_the_table_covers_its_enum_in_both_languages(table: labels.Table, enum: type) -> None:
    assert set(table) == {member.value for member in enum}
    for value, sentences in table.items():
        for language in Language:
            assert sentences.get(language), f"{value} has no {language.value} label"


def test_a_code_with_no_label_still_shows_something() -> None:
    """The impossible case, which must still be showable rather than raising."""
    assert labels.label(labels.SIDE, "sideways", Language.FA) == "sideways"
    assert labels.label(labels.SIDE, None, Language.FA) == ""


def test_a_trailing_stop_and_a_stop_do_not_share_a_sentence() -> None:
    """They are opposite outcomes wearing the same order type."""
    for language in Language:
        assert (
            labels.EXIT_REASON[ExitReason.SL][language]
            != labels.EXIT_REASON[ExitReason.TRAILING_SL][language]
        )
