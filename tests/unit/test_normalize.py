"""Text normalisation, tested against strings taken from the real corpus.

Every input here appeared verbatim in `corpus/*.jsonl`. That is deliberate: a
normaliser tested only against invented input is tested against the author's
imagination, which is exactly how the reference project shipped a prefilter
that matched nothing in the traffic it was pointed at.
"""

from __future__ import annotations

import unicodedata

import pytest

from src.parsing.normalize import (
    fix_leading_dot,
    fold_digits,
    normalize,
    normalized_lines,
    strip_emoji,
)


class TestDigits:
    def test_nfkc_alone_does_not_fold_persian_digits(self) -> None:
        """The assumption this module exists to correct.

        NFKC folds fullwidth Latin digits and leaves Persian ones untouched. A
        parser that trusts NFKC to normalise digits reads ``۵٪`` as no number at
        all.
        """
        assert unicodedata.normalize("NFKC", "１２３") == "123"
        assert unicodedata.normalize("NFKC", "۱۲۳") == "۱۲۳"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("۱۲۳", "123"),  # Persian, U+06F0..
            ("٤٥٦", "456"),  # Arabic-Indic, U+0660..
            ("۰۹", "09"),
        ],
    )
    def test_folds_both_digit_families(self, raw: str, expected: str) -> None:
        assert fold_digits(raw) == expected

    def test_persian_percent_and_thousands(self) -> None:
        assert normalize("۵٪ روی ۲۵,۰۰۰ دلار") == "5% روی 25,000 دلار"


class TestLetters:
    def test_arabic_yeh_and_kaf_become_persian(self) -> None:
        """Two keyboards, one word. ``تيپي`` and ``تیپی`` are both "TP"."""
        assert normalize("تيپي") == normalize("تیپی")
        assert normalize("كراس") == normalize("کراس")

    def test_zwnj_becomes_a_space_not_nothing(self) -> None:
        assert normalize("می‌شود") == "می شود"


class TestEmoji:
    def test_emoji_glued_to_a_keyword_leaves_the_keyword_intact(self) -> None:
        assert normalize("🎯تارگت:") == "تارگت:"
        assert normalize("❌استاپ") == "استاپ"

    def test_emoji_becomes_a_space_so_neighbours_do_not_weld(self) -> None:
        assert normalize("📉رمزارز RIVER") == "رمزارز RIVER"

    def test_trailing_marker_on_a_price_is_removed(self) -> None:
        assert normalize("0.04145✅") == "0.04145"

    def test_maths_and_currency_signs_survive(self) -> None:
        """``So`` is stripped; ``Sm`` and ``Sc`` carry meaning and are kept."""
        assert "$" in normalize("حجم ≥ ۵۰,۰۰۰$")
        assert "≥" in normalize("حجم ≥ ۵۰,۰۰۰$")

    def test_strip_emoji_is_available_on_its_own(self) -> None:
        assert strip_emoji("a🎯b") == "a b"


class TestLineStructure:
    def test_newlines_survive(self) -> None:
        """The whole point.

        In the largest channel the only thing identifying a number as the stop
        is that ``استاپ`` sits on the line above it.
        """
        raw = "ACE\nشورت\nمارکت\nاهرم 25\nکراس\n13 درصد از سرمایه \nاستاپ \n0.30\nتیپی\n0.20"
        assert normalized_lines(raw) == [
            "ACE",
            "شورت",
            "مارکت",
            "اهرم 25",
            "کراس",
            "13 درصد از سرمایه",
            "استاپ",
            "0.30",
            "تیپی",
            "0.20",
        ]

    def test_blank_lines_are_dropped_so_next_line_stays_next(self) -> None:
        """``Sl⭕️\\n\\n0.03907`` -- a gap between the label and its value."""
        assert normalized_lines("Sl⭕️\n\n0.03907") == ["Sl", "0.03907"]

    def test_horizontal_runs_collapse_but_lines_do_not_join(self) -> None:
        assert normalize("a  \t b\nc   d") == "a b\nc d"

    def test_nbsp_becomes_an_ordinary_space(self) -> None:
        assert normalize("Tp1:  0.60") == "Tp1: 0.60"

    def test_leading_space_before_a_label_is_stripped(self) -> None:
        """`` SL :0.67`` -- a stop whose label is not at column zero.

        Left alone, a line-anchored pattern misses it, the message still looks
        like a signal because the token ``SL`` is present somewhere, and the
        position opens with no stop.
        """
        assert normalized_lines(" SL :0.67") == ["SL :0.67"]


class TestContract:
    def test_idempotent(self) -> None:
        raw = "📉رمزارز RIVER\n15min\n\nبا لوریج 3 و در نقطه 2.5305 پوزیشن شورت باز کنید."
        once = normalize(raw)
        assert normalize(once) == once

    def test_empty_input(self) -> None:
        assert normalize("") == ""
        assert normalized_lines("") == []

    def test_directional_marks_inside_a_number_are_removed(self) -> None:
        """Telegram inserts RTL/LTR marks in mixed-direction text."""
        assert normalize("قیمت ‎45000‏") == "قیمت 45000"


class TestLeadingDot:
    """Channels write ".09478" for 0.09478; the missing zero is read aloud by
    every human and misread by machines that also weigh "maybe a zero was lost
    elsewhere"."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("Entry : .09478", "Entry : 0.09478"),
            (".5", "0.5"),
            ("استاپ\n.30", "استاپ\n0.30"),
            ("Entry: 0.09478", "Entry: 0.09478"),
            ("1.5 and 12.75", "1.5 and 12.75"),
            ("end of sentence.next line", "end of sentence.next line"),
        ],
    )
    def test_only_a_dot_with_no_digit_before_it_gains_a_zero(self, raw: str, expected: str) -> None:
        assert fix_leading_dot(raw) == expected

    def test_it_is_idempotent(self) -> None:
        once = fix_leading_dot("Entry : .09478")
        assert fix_leading_dot(once) == once
