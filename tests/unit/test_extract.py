"""The two-stage flow, and the rules the model's answer has to survive.

The provider is faked so the flow is deterministic. What is being tested is not
whether a model can read Persian -- that is measured against the corpus by
``scripts/parser_report.py`` -- but that a *badly behaved* model cannot cause a
trade. Most of these tests describe a provider returning something wrong and
assert that nothing tradable comes out.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from src.domain.enums import ParserKind, Side, SignalType
from src.parsing.extract import InMemoryBudget, read_message
from src.parsing.llm.port import (
    LLMRefusedError,
    LLMResult,
    LLMUnavailableError,
    LLMUsage,
)

SIGNAL = "ACE\nشورت\nمارکت\nاهرم 25\nکراس\n13 درصد از سرمایه \nاستاپ \n0.30\nتیپی\n0.20"
NO_LEVERAGE_SIGNAL = SIGNAL.replace("اهرم 25\n", "")
LIMIT_SIGNAL = "HBAR\nشورت\nلیمیت\n0.0848\nتیپی\n0.073\nاستاپ\n0.08745\nاهرم 75"

GOOD_PAYLOAD: dict = {
    "is_signal": True,
    "signal_type": "open",
    "symbol": "ACE",
    "side": "short",
    "entry_type": "market",
    "entries": [],
    "take_profits": ["0.20"],
    "stop_loss": "0.30",
    "leverage": 25,
    "confidence": 0.95,
}


class FakeProvider:
    """A provider that returns whatever the test tells it to."""

    def __init__(self, payload: dict | None = None, *, raises: Exception | None = None) -> None:
        self.payload = payload or {}
        self.raises = raises
        self.calls = 0
        self.last_instruction: str | None = None
        self.last_text: str | None = None

    @property
    def model(self) -> str:
        return "fake-model"

    async def extract(self, text: str, *, schema: dict, instruction: str) -> LLMResult:
        self.calls += 1
        self.last_text = text
        self.last_instruction = instruction
        if self.raises is not None:
            raise self.raises
        return LLMResult(payload=self.payload, usage=LLMUsage(model="fake-model", latency_ms=1))

    async def aclose(self) -> None:
        return None


class TestStageOneGatesStageTwo:
    async def test_noise_never_costs_a_call(self) -> None:
        provider = FakeProvider(GOOD_PAYLOAD)
        found = await read_message("مرسی استاد", provider=provider)
        assert provider.calls == 0
        assert found.rejection is not None
        assert found.rejection.code == "prefiltered"

    async def test_a_signal_reaches_the_model(self) -> None:
        provider = FakeProvider(GOOD_PAYLOAD)
        found = await read_message(SIGNAL, provider=provider)
        assert provider.calls == 1
        assert found.complete
        assert found.parser is ParserKind.LLM

    async def test_the_message_is_sent_verbatim(self) -> None:
        """The model sees the original text, not a normalised rewrite.

        Normalisation is for matching, not for meaning: stripping emoji and
        folding digits before the model reads it would throw away context it can
        use, and would make a corpus replay disagree with production.
        """
        provider = FakeProvider(GOOD_PAYLOAD)
        await read_message(SIGNAL, provider=provider)
        assert provider.last_text == SIGNAL


class TestModelAnswerIsValidated:
    async def test_a_signal_with_no_stop_is_complete_for_the_profile_default(self) -> None:
        """The parser cannot know the profile, so the planner supplies the stop.

        The old rule refused the whole signal; the owner asked for a venue-aware
        default instead (percentage on crypto, pips on a broker).
        """
        provider = FakeProvider({**GOOD_PAYLOAD, "stop_loss": None})
        found = await read_message(SIGNAL, provider=provider)
        assert found.complete, found.rejection
        assert found.rejection is None
        assert found.stop_loss is None

    async def test_geometry_failure_is_refused_not_corrected(self) -> None:
        """A short whose stop sits below its entry cannot be repaired."""
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "entry_type": "limit",
                "entries": ["0.13700"],
                "take_profits": ["0.012400"],
                "stop_loss": "0.01440",
            }
        )
        found = await read_message(SIGNAL, provider=provider)
        assert found.rejection is not None
        assert found.rejection.code == "stop_wrong_side"

    async def test_a_long_with_targets_below_the_entry_is_refused(self) -> None:
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "side": "long",
                "entry_type": "limit",
                "entries": ["0.00380"],
                "take_profits": ["0.000384"],
                "stop_loss": "0.0003615",
            }
        )
        found = await read_message(SIGNAL, provider=provider)
        assert found.rejection is not None
        assert found.rejection.code == "target_wrong_side"

    async def test_a_ladder_reaching_past_its_own_stop_is_refused(self) -> None:
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "side": "long",
                "entry_type": "limit",
                "entries": ["100", "80"],
                "take_profits": ["120"],
                "stop_loss": "90",
            }
        )
        found = await read_message(SIGNAL, provider=provider)
        assert found.rejection is not None
        assert found.rejection.code == "entry_past_stop"

    async def test_no_symbol_is_refused(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "symbol": None})
        found = await read_message("شورت\nمارکت\nاستاپ 0.30\nتیپی 0.20", provider=provider)
        assert found.rejection is not None
        assert found.rejection.code == "no_symbol"

    async def test_a_direction_word_is_not_a_symbol(self) -> None:
        """``#Buy 3774`` names no coin; "Buy" is the direction, not a ticker."""
        provider = FakeProvider({**GOOD_PAYLOAD, "symbol": "BUY", "side": None})
        found = await read_message("#Buy 3774", provider=provider)
        assert found.rejection is not None
        assert found.rejection.code == "no_symbol"

    async def test_no_side_is_refused(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "side": None})
        found = await read_message(SIGNAL, provider=provider)
        assert found.rejection is not None
        assert found.rejection.code == "no_side"

    async def test_absurd_leverage_is_refused(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "leverage": 5000})
        found = await read_message(NO_LEVERAGE_SIGNAL, provider=provider)
        assert found.rejection is not None
        assert found.rejection.code == "bad_leverage"


class TestMalformedProviderOutput:
    async def test_a_json_float_price_is_rejected_not_coerced(self) -> None:
        """The schema asks for strings.

        A number means the schema is not being enforced, and ``float(0.1)`` is
        already the wrong value before parsing starts. Dropping it turns into a
        clean "no stop" refusal rather than a subtly wrong order.
        """
        provider = FakeProvider({**GOOD_PAYLOAD, "stop_loss": 0.30})
        found = await read_message(SIGNAL, provider=provider)
        assert found.stop_loss is None
        assert found.rejection is not None

    async def test_a_negative_price_is_dropped(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "stop_loss": "-0.30"})
        found = await read_message(SIGNAL, provider=provider)
        assert found.stop_loss is None

    async def test_unparseable_price_is_dropped(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "take_profits": ["about 0.20", "0.19"]})
        found = await read_message(SIGNAL, provider=provider)
        assert found.take_profits == (Decimal("0.19"),)

    async def test_an_unknown_signal_type_is_not_an_open(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "signal_type": "buy_the_dip"})
        found = await read_message(SIGNAL, provider=provider)
        assert found.signal_type is SignalType.UNKNOWN
        assert not found.complete

    async def test_empty_payload(self) -> None:
        found = await read_message(SIGNAL, provider=FakeProvider({}))
        assert not found.complete

    async def test_confidence_is_clamped(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "confidence": 7.5})
        found = await read_message(SIGNAL, provider=provider)
        assert found.confidence == Decimal(1)


class TestManagementMessages:
    async def test_a_target_hit_is_not_an_open(self) -> None:
        provider = FakeProvider(
            {
                "is_signal": False,
                "signal_type": "partial_close",
                "symbol": "ACE",
                "side": None,
                "entries": [],
                "take_profits": [],
                "stop_loss": None,
                "leverage": None,
                "confidence": 0.9,
            }
        )
        found = await read_message("Tp1✅ 49%سووود", provider=provider)
        assert found.signal_type is SignalType.PARTIAL_CLOSE
        assert not found.complete

    async def test_a_management_label_is_never_actionable(self) -> None:
        """Recognised so it can be ignored -- never so it can be executed.

        Client decision, 2026-08-23: risk management belongs to the owner and to
        this bot, not to the signal channel. The model still labels these,
        because "this is not a new signal" is the answer that stops a
        move-your-stop note being opened as a position. Nothing downstream acts
        on the label, and no handling for it is built until the client asks.
        """
        provider = FakeProvider(
            {
                "is_signal": False,
                "signal_type": "update_sl",
                "symbol": "ACE",
                "side": None,
                "entries": [],
                "take_profits": [],
                "stop_loss": None,
                "leverage": None,
                "confidence": 0.8,
            }
        )
        found = await read_message("ACE\nلانگ\nاستاپ رو بزارید نقطه ورود 0.30", provider=provider)
        assert found.signal_type is SignalType.UPDATE_SL
        assert not found.complete


class TestFailureModes:
    async def test_a_refusal_is_not_reported_as_an_outage(self) -> None:
        """401/403 needs an operator, not patience.

        Reporting a dead key as "unavailable" invites waiting, which is exactly
        the wrong response.
        """
        provider = FakeProvider(raises=LLMRefusedError("HTTP 403"))
        found = await read_message(SIGNAL, provider=provider)
        assert found.rejection is not None
        assert found.rejection.code == "llm_refused"

    async def test_an_outage_never_becomes_a_guess(self) -> None:
        """No rule-based fallback. A signal we could not read is not traded."""
        provider = FakeProvider(raises=LLMUnavailableError("HTTP 503"))
        found = await read_message(SIGNAL, provider=provider)
        assert not found.complete
        assert found.rejection is not None
        assert found.rejection.code == "llm_unavailable"
        assert found.stop_loss is None

    async def test_the_cheaper_model_is_tried_once_on_an_outage(self) -> None:
        primary = FakeProvider(raises=LLMUnavailableError("HTTP 503"))
        secondary = FakeProvider(GOOD_PAYLOAD)
        found = await read_message(SIGNAL, provider=primary, fallback=secondary)
        assert primary.calls == 1
        assert secondary.calls == 1
        assert found.complete

    async def test_a_refusal_does_not_trigger_the_fallback(self) -> None:
        """A rejected key is rejected for the cheaper model too."""
        primary = FakeProvider(raises=LLMRefusedError("HTTP 401"))
        secondary = FakeProvider(GOOD_PAYLOAD)
        found = await read_message(SIGNAL, provider=primary, fallback=secondary)
        assert secondary.calls == 0
        assert found.rejection is not None

    async def test_no_provider_configured(self) -> None:
        found = await read_message(SIGNAL)
        assert found.rejection is not None
        assert found.rejection.code == "no_model"


class TestBudget:
    async def test_the_budget_stops_calls(self) -> None:
        provider = FakeProvider(GOOD_PAYLOAD)
        budget = InMemoryBudget(2)
        for _ in range(4):
            await read_message(SIGNAL, provider=provider, budget=budget)
        assert provider.calls == 2

    async def test_an_exhausted_budget_says_so(self) -> None:
        provider = FakeProvider(GOOD_PAYLOAD)
        budget = InMemoryBudget(0)
        found = await read_message(SIGNAL, provider=provider, budget=budget)
        assert provider.calls == 0
        assert found.rejection is not None
        assert found.rejection.code == "budget_exhausted"

    async def test_prefiltered_messages_do_not_spend_budget(self) -> None:
        provider = FakeProvider(GOOD_PAYLOAD)
        budget = InMemoryBudget(5)
        await read_message("سلام", provider=provider, budget=budget)
        assert budget.spent == 0


class TestReadFromTheMessage:
    async def test_a_common_asset_name_is_normalised_to_the_venue_ticker(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "symbol": "SILVER"})
        found = await read_message(
            "SILVER or XAG\nSHORT\nEntry 68.76\nTP 67.08\nSL 70.44",
            provider=provider,
        )
        assert found.symbol_raw == "XAG"

    async def test_market_plus_a_reference_keeps_that_reference(self) -> None:
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "symbol": "ETH",
                "side": "long",
                "entry_type": "market",
                "entries": [],
                "take_profits": ["2455"],
                "stop_loss": "2374",
            }
        )
        found = await read_message(
            "ETH LONG\nEntry range : Market + 2407\nTargets: 2455\nStop: 2374",
            provider=provider,
        )
        assert [zone.price for zone in found.entries] == [Decimal("2407")]

    @pytest.mark.parametrize(
        ("label", "expected"),
        [
            ("LV : MAX   (14) X", 14),
            ("LV : MAX   (10_12) X", 10),
            ("با لوریج ۸", 8),
            ("Leverage: 30", 30),
            ("LONG 50X", 50),
        ],
    )
    async def test_a_labelled_leverage_survives_when_the_model_omits_it(
        self, label: str, expected: int
    ) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "leverage": None})

        found = await read_message(f"{NO_LEVERAGE_SIGNAL}\n{label}", provider=provider)

        assert found.leverage == expected

    async def test_a_leverage_range_cannot_be_multiplied_by_the_model(self) -> None:
        """``اهرم5×10`` is a range, not the arithmetic expression 5×10.

        The lower end is deliberately used: both values satisfy the channel's
        range, and only the lower one cannot silently increase risk.
        """
        provider = FakeProvider({**GOOD_PAYLOAD, "leverage": 50})

        found = await read_message(f"{NO_LEVERAGE_SIGNAL}\nاهرم5×10", provider=provider)

        assert found.leverage == 5
        assert "leverage 5x read from the message label" in found.notes

    async def test_a_leverage_label_never_claims_a_price_on_the_next_line(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "leverage": None})
        raw = f"{NO_LEVERAGE_SIGNAL}\nاهرم رعایت شود\nورود 123"

        found = await read_message(raw, provider=provider)

        assert found.leverage is None

    async def test_an_imperative_exit_is_a_close_even_if_the_model_says_unknown(self) -> None:
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "is_signal": False,
                "signal_type": "unknown",
                "symbol": "AKE",
                "side": None,
            }
        )
        found = await read_message(
            "لانگ AKE روی نقطه ورود خروج بزنید و فقط پوزیشن SHORT هولد می‌کنیم",
            provider=provider,
        )
        assert found.signal_type is SignalType.CLOSE

    @pytest.mark.parametrize(
        "text",
        [
            "23% نوووش جووونتون 😍 سیو سود کنید همراه روند هستیم تا تارگت ها",
            "FARTCOIN 35% چه پامپ زیبایی 😍 نوش جونتون",
            "15% سووود 😍 بریم واسه تارگتا",
            "برآیند کانال: +742٪ سود و 50٪ ضرر و 1 سیگنال لغو شده",
        ],
    )
    async def test_a_profit_result_is_a_report_even_if_the_model_says_unknown(
        self, text: str
    ) -> None:
        provider = FakeProvider(
            {**GOOD_PAYLOAD, "is_signal": False, "signal_type": "unknown", "symbol": None}
        )
        found = await read_message(text, provider=provider)
        assert found.signal_type is SignalType.REPORT

    async def test_an_immediate_persian_entry_is_market_when_the_model_omits_the_type(
        self,
    ) -> None:
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "symbol": "SUI",
                "side": "short",
                "entry_type": None,
                "entries": [],
                "take_profits": [],
                "stop_loss": None,
                "leverage": 50,
            }
        )
        found = await read_message(
            "SUI\nبا اهرم 50 شورت بگیرید\nمدیریت سرمایه رعایت شه",
            provider=provider,
        )
        from src.domain.enums import EntryOrderType

        assert found.order_type is EntryOrderType.MARKET

    async def test_the_models_entry_type_wins(self) -> None:
        """v2 read the order type off the text, and the text lied.

        "Entry / Limit order (مارکت) : 0.1420" is a template with the channel's
        choice in brackets; a keyword search finds "limit" first. The model is
        asked now, and its answer is the one used.
        """
        from src.domain.enums import EntryOrderType

        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "entry_type": "market",
                "side": "long",
                "entries": ["0.1420"],
                "take_profits": ["0.1469"],
                "stop_loss": "0.1363",
                "symbol": "AT",
            }
        )
        found = await read_message(
            "↗️ $AT| 🔼LONG PLAN SCALPING\n🛒 Entry / Limit order (مارکت )  : 0.1420\n"
            "✅Target 1 :0.1469\n🚫 Stoploss:  0.1363",
            provider=provider,
        )
        assert found.order_type is EntryOrderType.MARKET
        assert found.complete

    async def test_the_text_still_decides_when_the_model_says_nothing(self) -> None:
        from src.domain.enums import EntryOrderType

        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "entry_type": None,
                "entries": ["0.0848"],
                "take_profits": ["0.073"],
                "stop_loss": "0.08745",
                "symbol": "HBAR",
            }
        )
        found = await read_message(LIMIT_SIGNAL, provider=provider)
        assert found.order_type is EntryOrderType.LIMIT

    async def test_capital_percentage_is_recorded_then_ignored(self) -> None:
        provider = FakeProvider(GOOD_PAYLOAD)
        found = await read_message(SIGNAL, provider=provider)
        assert found.capital_pct == Decimal(13)
        intent = found.to_intent("ACE/USDT:USDT")
        # It reaches the risk engine as provenance, never as a size.
        assert intent.source["capital_pct"] == "13"


class TestIntent:
    async def test_converts_for_the_risk_engine(self) -> None:
        provider = FakeProvider(GOOD_PAYLOAD)
        found = await read_message(SIGNAL, provider=provider)
        intent = found.to_intent("ACE/USDT:USDT")
        assert intent.symbol == "ACE/USDT:USDT"
        assert intent.side is Side.SHORT
        assert intent.stop_loss == Decimal("0.30")

    async def test_refuses_without_a_side(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "side": None})
        found = await read_message(SIGNAL, provider=provider)
        with pytest.raises(ValueError, match="side"):
            found.to_intent("ACE/USDT:USDT")


class TestWhatTheClientsChannelsWrite:
    """v3, from three thousand messages of the client's six channels."""

    async def test_a_direction_the_numbers_state_is_read_from_them(self) -> None:
        # "HYPE | Entry 83.064 | TP 82.212 81.423 | SL 84.156" -- never says short.
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "symbol": "HYPE",
                "side": None,
                "entry_type": "limit",
                "entries": ["83.064", "83.920"],
                "take_profits": ["82.212", "81.423"],
                "stop_loss": "84.156",
            }
        )
        found = await read_message("HYPE\nEntry\n83.064\nTP\n82.212\nSL\n84.156", provider=provider)
        assert found.complete, found.rejection
        assert found.side is Side.SHORT
        assert any("direction" in note for note in found.notes)

    async def test_numbers_that_disagree_still_state_no_direction(self) -> None:
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "side": None,
                "entry_type": "limit",
                "entries": ["100"],
                "take_profits": ["110", "95"],
                "stop_loss": "90",
            }
        )
        found = await read_message(SIGNAL, provider=provider)
        assert found.rejection is not None
        assert found.rejection.code == "no_side"

    async def test_a_stop_and_targets_with_no_entry_is_a_market_entry(self) -> None:
        # "Useless | 🔻Short | Tp1:0.150 | Tp2:0.140 | Sl:0.17 | Leverage:10X"
        from src.domain.enums import EntryOrderType

        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "symbol": "USELESS",
                "entry_type": None,
                "entries": [],
                "take_profits": ["0.150", "0.140"],
                "stop_loss": "0.17",
            }
        )
        found = await read_message(
            "Useless\n\n🔻Short\n\nTp1:0.150\nTp2:0.140\n\nSl:0.17\n\nLeverage:10X",
            provider=provider,
        )
        assert found.complete, found.rejection
        assert found.order_type is EntryOrderType.MARKET

    async def test_a_heads_up_with_no_numbers_is_still_not_tradable(self) -> None:
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "symbol": "UB",
                "side": "long",
                "entry_type": None,
                "entries": [],
                "take_profits": [],
                "stop_loss": None,
            }
        )
        found = await read_message("UB\n\n🟢long\n\n10X", provider=provider)
        assert not found.complete
        assert found.rejection is not None and found.rejection.code == "no_entry"

    async def test_one_target_with_a_lost_dot_is_dropped_not_the_signal(self) -> None:
        # "$CLANKER short at 13.25 | Target 2 : 1193" -- 11.93.
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "symbol": "CLANKER",
                "entry_type": "market",
                "entries": ["13.25"],
                "take_profits": ["12.52", "1193", "11.41"],
                "stop_loss": "13.83",
            }
        )
        found = await read_message(SIGNAL, provider=provider)
        assert found.complete, found.rejection
        assert found.take_profits == (Decimal("12.52"), Decimal("11.41"))

    async def test_every_target_on_the_wrong_side_is_still_refused(self) -> None:
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "side": "long",
                "entry_type": "limit",
                "entries": ["0.1082"],
                "take_profits": ["0.1034", "0.0993"],
                "stop_loss": "0.10",
            }
        )
        found = await read_message(SIGNAL, provider=provider)
        assert found.rejection is not None
        assert found.rejection.code == "target_wrong_side"

    async def test_an_entry_rung_with_a_missing_zero_is_dropped(self) -> None:
        # "TAC | Entry1 : 0.0055 | Entry2 : 0.053"
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "symbol": "TAC",
                "side": "long",
                "entry_type": "limit",
                "entries": ["0.0055", "0.053"],
                "take_profits": ["0.00565", "0.0060"],
                "stop_loss": "0.0053",
            }
        )
        found = await read_message(SIGNAL, provider=provider)
        assert found.complete, found.rejection
        assert [zone.price for zone in found.entries] == [Decimal("0.0055")]

    async def test_a_market_entry_is_judged_by_its_stop_and_targets(self) -> None:
        # "Entry: (مارکت) :0.004685 | Target 1 : 0.04837 | Stoploss: 0.04528"
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "symbol": "ZKC",
                "side": "long",
                "entry_type": "market",
                "entries": ["0.004685"],
                "take_profits": ["0.04837", "0.04958"],
                "stop_loss": "0.04528",
            }
        )
        found = await read_message(SIGNAL, provider=provider)
        assert found.complete, found.rejection

    @pytest.mark.parametrize(
        ("written", "ticker"),
        [
            ("$ENA", "ENA"),
            ("#TAO", "TAO"),
            ("BASUSDT.P", "BAS"),
            ("Q /USDT.P", "Q"),
            ("$LINK /USDT", "LINK"),
            ("MORPHOUSDT", "MORPHO"),
            ("1000SHIB", "1000SHIB"),
            ("S", "S"),
        ],
    )
    async def test_the_ticker_loses_its_decoration(self, written: str, ticker: str) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "symbol": written})
        found = await read_message(SIGNAL, provider=provider)
        assert found.symbol_raw == ticker

    async def test_a_result_report_is_not_a_signal(self) -> None:
        provider = FakeProvider(
            {**GOOD_PAYLOAD, "is_signal": False, "signal_type": "report", "symbol": "SUI"}
        )
        found = await read_message(
            "🪙$SUIUSDT\n\nTP1✅💥💥              37🛍💵\n\nنــــوش دلتون", provider=provider
        )
        assert found.signal_type is SignalType.REPORT
        assert not found.complete

    async def test_context_reaches_the_model_marked_as_context(self) -> None:
        provider = FakeProvider(GOOD_PAYLOAD)
        await read_message(SIGNAL, provider=provider, context=["EGLD\n5.159\nLong🟢"])
        assert provider.last_text is not None
        assert provider.last_text.startswith("CONTEXT:\nEGLD")
        assert provider.last_text.endswith(f"CURRENT:\n{SIGNAL}")


class TestACoinAloneOnTheFirstLine:
    @pytest.mark.parametrize(
        ("text", "ticker"),
        [
            ("HYPE\n\nEntry\n83.064✅\n\nTP✅\n82.212✅\n\nSL⭕️\n84.156", "HYPE"),
            ("4\n\n🟢LONG\n\nEntry 0.018293\n\nTP1: 0.0209\n\nSL: 0.017590", "4"),
            ("SOL✔️\n\n🔴🔴🔴\nEntry\n102.90\nTp\n101.78\nSl\n106.39", "SOL"),
        ],
    )
    async def test_it_is_taken_when_the_model_names_none(self, text: str, ticker: str) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "symbol": None})
        found = await read_message(text, provider=provider)
        assert found.symbol_raw == ticker

    @pytest.mark.parametrize("first", ["Entry: 0.5", "LONG", "🔥 سیگنال ویژه", "BTC LONG 10X"])
    async def test_a_first_line_that_is_not_one_ticker_is_not_guessed(self, first: str) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "symbol": None})
        found = await read_message(f"{first}\nstop 0.30\ntp 0.20", provider=provider)
        assert found.symbol_raw is None


class TestLeadingDotPrices:
    """A price written ".09478" reached the model as-is and came back as *two*
    readings, 0.009478 and 0.09478; whichever landed first anchored the entry
    pruning, so the tenfold typo survived and the right price was pruned
    (signal 3016, 2026-09-29). The fix belongs in the text, before any reader
    forms a second opinion."""

    async def test_the_model_sees_the_zero_it_cannot_bother_to_type(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "entry_type": "limit", "entries": ["0.09478"]})
        await read_message("Doge\nSHORT\nEntry : .09478\nSl 0.09681\nTp 0.09415", provider=provider)
        assert provider.last_text is not None
        assert "0.09478" in provider.last_text
        assert ".09478" not in provider.last_text.replace("0.09478", "")

    async def test_a_leading_dot_price_parses_at_its_written_magnitude(self) -> None:
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "symbol": "DOGE",
                "side": "short",
                "entry_type": "limit",
                "entries": ["0.09478"],
                "take_profits": ["0.09415"],
                "stop_loss": "0.09681",
            }
        )
        found = await read_message(
            "Doge\nSHORT\nEntry : .09478\nTp 0.09415\nSl 0.09681", provider=provider
        )
        assert found.rejection is None
        assert found.entries[0].price == Decimal("0.09478")

    async def test_a_zero_is_not_prepended_to_a_price_that_has_one(self) -> None:
        provider = FakeProvider({**GOOD_PAYLOAD, "entry_type": "limit", "entries": ["0.09478"]})
        await read_message("Doge\nSHORT\nEntry: 0.09478\nSl 0.09681\nTp 0.09415", provider=provider)
        assert provider.last_text is not None
        assert "0.09478" in provider.last_text
        assert "00.09478" not in provider.last_text


class TestDuplicateEntries:
    """A model hedging its reading returns one price twice ("Entry:01609" came
    back as 0.1609 twice). Under one-trade-per-rung that would be two identical
    trades for one line of the channel's text."""

    async def test_a_repeated_price_becomes_one_rung(self) -> None:
        provider = FakeProvider(
            {
                **GOOD_PAYLOAD,
                "symbol": "APE",
                "side": "short",
                "entry_type": "limit",
                "entries": ["0.1609", "0.1609"],
                "take_profits": ["0.160", "0.159"],
                "stop_loss": "0.166",
            }
        )
        found = await read_message("Ape\nSHORT\nEntry:01609\nTp 0.160\nSl 0.166", provider=provider)
        assert found.rejection is None, found.rejection
        assert len(found.entries) == 1
        assert any("duplicate entry" in note for note in found.notes)
