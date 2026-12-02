"""Folding Telegram's two spellings of a chat id into one.

This is a small module with an outsized failure mode, which is why it has its
own test file. Get it wrong and the watched set never matches an incoming
event: every message is ignored, nothing raises, nothing is logged as an error,
and the bot looks like it is running fine while hearing nothing. The tests
below are the only thing standing between that and a week of no trades.
"""

from __future__ import annotations

import pytest

from src.ingestion.identity import CHANNEL_PREFIX, bare_chat_id, channel_form

#: Real ids from this project's own channels, in both spellings.
REAL_CHANNELS = [
    (-1002221745662, 2221745662),  # @cryptosdo
    (-1002491756266, 2491756266),  # the private one
    (-1004309560816, 4309560816),  # @testttt1265
    (-1001634181716, 1634181716),  # @cryptomahanbit
]


class TestFolding:
    @pytest.mark.parametrize(("event_form", "bare"), REAL_CHANNELS)
    def test_event_form_folds_to_the_stored_form(self, event_form: int, bare: int) -> None:
        """``event.chat_id`` and ``dialog.entity.id`` must agree.

        The first is what the listener receives; the second is what
        ``add_channel.py`` stored. If these two ever disagree the filter is a
        no-op that reports success.
        """
        assert bare_chat_id(event_form) == bare

    @pytest.mark.parametrize(("_event_form", "bare"), REAL_CHANNELS)
    def test_already_bare_is_left_alone(self, _event_form: int, bare: int) -> None:
        assert bare_chat_id(bare) == bare

    def test_idempotent(self) -> None:
        assert bare_chat_id(bare_chat_id(-1002221745662)) == bare_chat_id(-1002221745662)

    def test_zero(self) -> None:
        assert bare_chat_id(0) == 0

    def test_a_legacy_group_keeps_its_magnitude(self) -> None:
        """A negative id that is not in ``-100…`` form is a small group.

        Stripping three digits off it would invent a different chat.
        """
        assert bare_chat_id(-12345) == 12345

    def test_a_short_negative_id_is_not_mistaken_for_a_prefix(self) -> None:
        """``-100`` itself has no id after the prefix; it must not become 0."""
        assert bare_chat_id(-100) == 100


class TestChannelForm:
    @pytest.mark.parametrize(("event_form", "bare"), REAL_CHANNELS)
    def test_round_trip(self, event_form: int, bare: int) -> None:
        """Needed by the backfill, which hands an id back to Telethon."""
        assert channel_form(bare) == event_form

    @pytest.mark.parametrize(("event_form", "_bare"), REAL_CHANNELS)
    def test_folding_a_round_trip_is_stable(self, event_form: int, _bare: int) -> None:
        assert bare_chat_id(channel_form(bare_chat_id(event_form))) == bare_chat_id(event_form)

    def test_the_prefix_matches_telegrams_convention(self) -> None:
        assert CHANNEL_PREFIX == -1000000000000
