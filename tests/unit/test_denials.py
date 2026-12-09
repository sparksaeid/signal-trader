"""A refusal the owner can act on: which setting, and how far off.

The client's question of 2026-09-16 -- "what does 'the risk of this trade is
above the profile ceiling' mean?" -- came from a message that named the rule
and printed ``loss_usd: 10915.46 · risk_pct: 11.000 · limit_pct: 3.000000``
under it.
"""

from __future__ import annotations

import pytest

from src.domain.deny import DenyCode, label
from src.domain.enums import Language
from src.notifications.denials import explain

pytestmark = pytest.mark.unit


def test_risk_exceeded_names_both_settings_and_the_numbers() -> None:
    text = explain(
        DenyCode.RISK_EXCEEDED,
        {"loss_usd": "10915.46", "risk_pct": "11.000", "limit_pct": "3.000000"},
        Language.FA,
    )
    assert "10,915.46" in text
    assert "11٪" in text and "3٪" in text
    assert "ریسک هر معامله" in text and "سقف ریسک هر معامله" in text


def test_a_market_that_ran_away_says_by_how_much() -> None:
    text = explain(
        DenyCode.PRICE_MOVED,
        {
            "why": "drift",
            "market": "70000",
            "written": "68000",
            "drift_pct": "2.94",
            "limit_pct": "2",
        },
        Language.EN,
    )
    assert "68,000" in text and "70,000" in text and "2.94%" in text


def test_every_target_passed_names_the_price_and_the_option() -> None:
    text = explain(
        DenyCode.PRICE_MOVED,
        {"why": "all_targets_passed", "market": "3765.5", "targets": 3},
        Language.FA,
    )
    assert "3,765.5" in text
    assert "ورود بدون هدف" in text


def test_a_code_without_numbers_falls_back_to_its_label() -> None:
    assert explain(DenyCode.KILL_SWITCH, {}, Language.FA) == label(DenyCode.KILL_SWITCH)


def test_missing_numbers_fall_back_rather_than_print_blanks() -> None:
    assert explain(DenyCode.RISK_EXCEEDED, {}, Language.EN) == label(
        DenyCode.RISK_EXCEEDED, Language.EN
    )


def test_an_unknown_code_is_shown_as_it_is() -> None:
    assert explain("something_new", None, Language.FA) == "something_new"


def test_a_total_cap_names_what_the_new_trade_adds() -> None:
    text = explain(
        DenyCode.MAX_TOTAL_NOTIONAL,
        {"open_usd": "0", "adding_usd": "1085", "limit_usd": "500"},
        Language.EN,
    )
    assert "adds" in text and "500" in text and ("1085" in text or "1,085" in text)


def test_a_minimum_lot_says_what_the_smallest_order_risks() -> None:
    """ "Below minimum" without the gap is a dead end on a small account."""
    text = explain(
        DenyCode.BELOW_MIN_NOTIONAL,
        {
            "qty": "0",
            "minimum": "0.01",
            "min_risk_usd": "10.00",
            "risk_budget_usd": "0.97",
            "equity": "97.21",
        },
        Language.EN,
    )
    assert "0.01" in text and "10 USD" in text and "0.97" in text


@pytest.mark.parametrize("code", list(DenyCode))
@pytest.mark.parametrize("language", list(Language))
def test_every_code_explains_without_raising(code: DenyCode, language: Language) -> None:
    assert explain(code, {}, language)
