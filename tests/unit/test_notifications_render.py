"""Every message the owner can receive, rendered before it can be sent.

The suite is deliberately exhaustive rather than representative. A notification
is the only evidence the owner has that any of this works, and the failure mode
of a broken template is silence -- so the grid of *kind × language* is walked in
full, with ``StrictUndefined``, which turns "the template asks for a key nothing
writes" from a runtime dash into a build failure.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.domain.enums import Language, NotificationKind
from src.notifications import format as fmt
from src.notifications import labels
from src.notifications.render import BOT_TEMPLATES, TEMPLATE_ROOT, Renderer
from tests.support.notifications import ALTERNATIVE_SHAPES, SAMPLE_PAYLOADS

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def renderer() -> Renderer:
    """Compiled once, strictly.

    Synchronous on purpose: loading reads every template file, and that is the
    one thing this module is built to keep off the event loop.
    """
    return Renderer.load(strict=True)


class TestTheCatalogueIsComplete:
    def test_every_kind_has_a_template_in_both_languages(self) -> None:
        for language in Language:
            for kind in NotificationKind:
                path = TEMPLATE_ROOT / language.value / f"{kind.value}.html.j2"
                assert path.is_file(), f"missing {path}"

    def test_every_bot_reply_has_a_template_in_both_languages(self) -> None:
        for language in Language:
            for name in BOT_TEMPLATES:
                path = TEMPLATE_ROOT / language.value / f"{name}.html.j2"
                assert path.is_file(), f"missing {path}"

    def test_the_two_languages_hold_exactly_the_same_messages(self) -> None:
        """A message that exists only in English is a message the owner never gets."""
        fa = {p.name for p in (TEMPLATE_ROOT / "fa").glob("*.html.j2")}
        en = {p.name for p in (TEMPLATE_ROOT / "en").glob("*.html.j2")}
        assert fa == en

    def test_every_kind_has_a_sample_payload(self) -> None:
        """The contract file is what proves the templates match the producers."""
        assert set(SAMPLE_PAYLOADS) == set(NotificationKind)

    def test_every_kind_has_a_title_and_an_icon(self) -> None:
        for kind in NotificationKind:
            assert kind in labels.ICON
            for language in Language:
                assert labels.TITLE[kind][language]


class TestRendering:
    @pytest.mark.parametrize("kind", list(NotificationKind), ids=lambda k: k.value)
    @pytest.mark.parametrize("language", list(Language), ids=lambda lang: lang.value)
    def test_every_kind_renders_in_every_language(
        self, renderer: Renderer, kind: NotificationKind, language: Language
    ) -> None:
        rendered = renderer.notification(kind, SAMPLE_PAYLOADS[kind], language=language)
        assert rendered.text.strip()
        assert rendered.parse_mode == "HTML"

    @pytest.mark.parametrize(
        ("description", "kind", "payload"),
        ALTERNATIVE_SHAPES,
        ids=[case[0] for case in ALTERNATIVE_SHAPES],
    )
    @pytest.mark.parametrize("language", list(Language), ids=lambda lang: lang.value)
    def test_the_other_shapes_each_kind_arrives_in(
        self,
        renderer: Renderer,
        description: str,
        kind: NotificationKind,
        payload: dict,
        language: Language,
    ) -> None:
        assert renderer.notification(kind, payload, language=language).text.strip()

    def test_the_message_says_what_happened(self, renderer: Renderer) -> None:
        text = renderer.notification(
            NotificationKind.ORDERS_REGISTERED,
            SAMPLE_PAYLOADS[NotificationKind.ORDERS_REGISTERED],
            language=Language.FA,
        ).text
        assert "BTC/USDT:USDT" in text
        assert "0.3494" in text  # the quantity, without its twenty trailing zeros
        assert "108,000" in text  # the stop, grouped
        assert "#42" in text

    def test_a_trailed_stop_is_not_reported_as_a_plain_stop(self, renderer: Renderer) -> None:
        """The distinction that decides whether the owner made money or lost it."""
        trailed = SAMPLE_PAYLOADS[NotificationKind.SL_HIT]
        plain = {**trailed, "trailed": False, "stop_price": trailed["initial_stop_price"]}

        one = renderer.notification(NotificationKind.SL_HIT, trailed, language=Language.FA).text
        two = renderer.notification(NotificationKind.SL_HIT, plain, language=Language.FA).text
        assert one != two
        assert "متحرک" in one
        assert "متحرک" not in two

    def test_the_kill_switch_message_says_what_it_did_not_do(self, renderer: Renderer) -> None:
        """An owner reading this at 3am must not think their positions were closed."""
        text = renderer.notification(
            NotificationKind.KILL_SWITCH,
            SAMPLE_PAYLOADS[NotificationKind.KILL_SWITCH],
            language=Language.EN,
        ).text
        assert "untouched" in text.lower()
        assert "still managed" in text.lower()

        persian = renderer.notification(
            NotificationKind.KILL_SWITCH,
            SAMPLE_PAYLOADS[NotificationKind.KILL_SWITCH],
            language=Language.FA,
        ).text
        assert "دست‌نخورده" in persian


class TestLayout:
    """The title is a line of its own.

    ``trim_blocks`` removes the newline after a block tag, so a line that *ends*
    in ``{% endif %}`` runs into the next one unless a blank line follows. Two
    templates had lost theirs, and the owner's chat read "پوزیشن بسته
    شدETH/USDT" and "به 2,495پس از هدف 2" (found in the sent outbox,
    2026-09-16).
    """

    @pytest.mark.parametrize("language", list(Language))
    @pytest.mark.parametrize(
        "kind",
        [
            kind
            for kind in NotificationKind
            # A system error names the position inside its sentence.
            if "symbol" in SAMPLE_PAYLOADS[kind] and kind is not NotificationKind.SYSTEM_ERROR
        ],
    )
    def test_the_symbol_starts_its_own_line(
        self, renderer: Renderer, kind: NotificationKind, language: Language
    ) -> None:
        text = renderer.notification(kind, SAMPLE_PAYLOADS[kind], language=language).as_plain().text
        symbol = str(SAMPLE_PAYLOADS[kind]["symbol"])
        assert any(line.startswith(symbol) for line in text.splitlines()), text

    def test_no_template_line_ends_in_a_tag_that_eats_the_break(self) -> None:
        import re

        single_tag = re.compile(r"^\s*\{%[^%]*%\}\s*$")
        offenders = []
        for path in sorted(TEMPLATE_ROOT.rglob("*.j2")):
            lines = path.read_text(encoding="utf-8").split("\n")
            for number, line in enumerate(lines[:-1], start=1):
                if (
                    line.endswith("%}")
                    and not single_tag.match(line)
                    and lines[number].strip() != ""
                ):
                    offenders.append(f"{path.relative_to(TEMPLATE_ROOT)}:{number}")
        assert offenders == []


class TestPayloadsAreData:
    def test_a_payload_cannot_inject_markup(self, renderer: Renderer) -> None:
        """A channel title is text the owner does not control, arriving from Telegram."""
        payload = {
            **SAMPLE_PAYLOADS[NotificationKind.SIGNAL_DENIED],
            "account": "<b>not bold</b>",
        }
        text = renderer.notification(
            NotificationKind.SIGNAL_DENIED, payload, language=Language.FA
        ).text
        assert "<b>not bold</b>" not in text
        assert "&lt;b&gt;not bold&lt;/b&gt;" in text

    def test_quotes_arrive_as_the_entity_telegram_knows(self, renderer: Renderer) -> None:
        """Exchange errors quote their own JSON, and Telegram shows ``&#34;`` literally."""
        text = renderer.notification(
            NotificationKind.ACCOUNT_UNHEALTHY,
            SAMPLE_PAYLOADS[NotificationKind.ACCOUNT_UNHEALTHY],
            language=Language.EN,
        ).text
        assert "&#34;" not in text
        assert "&quot;code&quot;" in text

    def test_a_payload_key_never_shadows_the_message_title(self, renderer: Renderer) -> None:
        """``system_error`` carries a payload key literally called ``kind``."""
        text = renderer.notification(
            NotificationKind.SYSTEM_ERROR,
            SAMPLE_PAYLOADS[NotificationKind.SYSTEM_ERROR],
            language=Language.FA,
        ).text
        assert labels.TITLE[NotificationKind.SYSTEM_ERROR][Language.FA] in text


class TestNothingCanSilenceTheOwner:
    def test_a_broken_template_still_produces_a_message(self) -> None:
        """The fallback carries the raw facts rather than nothing at all."""
        renderer = Renderer.load(strict=True)
        # Strict mode plus a payload missing every key is exactly the shape of a
        # producer/template disagreement in production.
        rendered = renderer.notification(
            NotificationKind.TP_HIT, {"trade_id": 42}, language=Language.FA
        )
        assert "42" in rendered.text
        assert "tp_hit" in rendered.text
        assert rendered.parse_mode is None

    def test_a_lenient_renderer_prints_a_dash_rather_than_failing(self) -> None:
        rendered = Renderer.load().notification(
            NotificationKind.TP_HIT,
            {"trade_id": 42, "symbol": "BTC/USDT:USDT", "side": "long", "tp_index": 1},
            language=Language.FA,
        )
        assert fmt.MISSING in rendered.text
        assert "#42" in rendered.text

    def test_stripping_markup_leaves_the_sentence(self, renderer: Renderer) -> None:
        rendered = renderer.notification(
            NotificationKind.TP_HIT,
            SAMPLE_PAYLOADS[NotificationKind.TP_HIT],
            language=Language.EN,
        )
        plain = rendered.as_plain()
        assert plain.parse_mode is None
        assert "<" not in plain.text
        assert "Target 1 hit" in plain.text


class TestNumbers:
    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("110000.00000000000000000000", "110,000"),
            ("0.34940000", "0.3494"),
            (Decimal("-1234.5"), "-1,234.5"),
            (0, "0"),
            (None, fmt.MISSING),
            ("not a number", fmt.MISSING),
        ],
    )
    def test_numbers_read_the_way_a_person_writes_them(self, value: object, expected: str) -> None:
        assert fmt.number(value) == expected

    def test_a_tiny_price_is_never_rounded_to_zero(self) -> None:
        """Two decimals is right for USDT and wrong for a coin priced at 0.0000012."""
        assert fmt.number("0.00000123", max_dp=2) == "0.00000123"
        assert fmt.money("0.0000004") == "0.0000004"

    def test_zero_stays_zero(self) -> None:
        assert fmt.money("0") == "0.00"
        assert fmt.signed("0") == "0.00"

    def test_profit_and_loss_always_carry_their_sign(self) -> None:
        assert fmt.signed("184.32") == "+184.32"
        assert fmt.signed("-42.1") == "-42.10"

    def test_percentages_are_stored_as_written(self) -> None:
        assert fmt.percent("2.5") == "2.5%"
