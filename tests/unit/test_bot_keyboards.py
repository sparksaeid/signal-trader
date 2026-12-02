"""The buttons, and the two decisions encoded in them."""

from __future__ import annotations

import pytest

from src.bot import keyboards
from src.bot.keyboards import CloseCb, PauseCb, ReleaseCb
from src.config.settings import Settings
from src.domain.enums import Language, NotificationKind

pytestmark = pytest.mark.unit


def settings_with(base_url: str) -> Settings:
    return Settings(_env_file=None, app_env="dev", public_base_url=base_url)


class TestTheMiniAppButton:
    def test_it_is_offered_over_https(self) -> None:
        menu = keyboards.main_menu(settings_with("https://sst.example.com"), Language.FA)

        assert menu is not None
        assert menu.inline_keyboard[0][0].web_app is not None

    def test_it_is_left_out_over_plain_http(self) -> None:
        """Telegram refuses to open a web app over HTTP, and a button that fails
        when tapped is worse than no button."""
        assert keyboards.main_menu(settings_with("http://localhost:8080"), Language.FA) is None

    def test_status_still_offers_refresh_without_it(self) -> None:
        menu = keyboards.status_menu(settings_with("http://localhost:8080"), Language.FA)

        assert len(menu.inline_keyboard) == 1
        assert menu.inline_keyboard[0][0].callback_data is not None


class TestCallbackData:
    @pytest.mark.parametrize("language", list(Language))
    def test_every_button_is_labelled_in_both_languages(self, language: Language) -> None:
        for name in keyboards.BUTTONS:
            assert keyboards.label(name, language)

    def test_a_close_button_carries_the_trade_it_closes(self) -> None:
        """Not "the position on the message you tapped": that message scrolls."""
        packed = keyboards.close_menu(42, Language.FA).inline_keyboard[0][0].callback_data

        assert packed is not None
        assert CloseCb.unpack(packed).trade_id == 42

    def test_the_confirmation_keeps_the_same_trade(self) -> None:
        markup = keyboards.close_menu(42, Language.FA, confirmed=True)
        confirm = markup.inline_keyboard[0][0].callback_data or ""

        unpacked = CloseCb.unpack(confirm)
        assert unpacked.trade_id == 42
        assert unpacked.confirmed

    def test_cancelling_a_close_names_no_trade(self) -> None:
        markup = keyboards.close_menu(42, Language.FA, confirmed=True)
        cancel = markup.inline_keyboard[1][0].callback_data or ""

        assert CloseCb.unpack(cancel).trade_id == 0

    def test_pause_offers_durations_rather_than_free_text(self) -> None:
        markup = keyboards.pause_menu(Language.FA)
        minutes = [
            PauseCb.unpack(button.callback_data or "").minutes
            for row in markup.inline_keyboard
            for button in row
        ]

        assert minutes == [60, 240, 720, 1440, 0]

    def test_releasing_the_kill_switch_offers_both_answers(self) -> None:
        markup = keyboards.release_menu(Language.EN)
        answers = [
            ReleaseCb.unpack(button.callback_data or "").confirmed
            for row in markup.inline_keyboard
            for button in row
        ]

        assert answers == [True, False]


class TestButtonsUnderNotifications:
    def test_the_message_that_says_a_position_exists_can_close_it(self) -> None:
        markup = keyboards.for_notification(
            NotificationKind.POSITION_OPENED, {"trade_id": 42}, Language.FA
        )

        assert markup is not None
        assert CloseCb.unpack(markup.inline_keyboard[0][0].callback_data or "").trade_id == 42

    @pytest.mark.parametrize(
        "kind",
        [NotificationKind.TP_HIT, NotificationKind.POSITION_CLOSED, NotificationKind.SL_HIT],
        ids=lambda kind: kind.value,
    )
    def test_nothing_else_carries_a_destructive_action(self, kind: NotificationKind) -> None:
        """A close button under "position closed" would close nothing."""
        assert keyboards.for_notification(kind, {"trade_id": 42}, Language.FA) is None

    def test_a_payload_without_a_trade_id_gets_no_button(self) -> None:
        assert keyboards.for_notification(NotificationKind.POSITION_OPENED, {}, Language.FA) is None
