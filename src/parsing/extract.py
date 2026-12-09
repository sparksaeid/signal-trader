"""Reading a message, in two stages.

    prefilter (cheap regex)  ->  model (decide + extract)  ->  validate

**Stage one** drops what obviously is not a signal -- chat, advertising, a
screenshot with no caption. It does not extract prices and it does not decide
what a message *is*; it only decides whether the message is worth a model call.
See :mod:`src.parsing.prefilter`.

**Stage two** is the model, and it is on the main path rather than in reserve.
It answers both questions at once: is this actually a trading signal, and if so
what are its numbers. Both come back through one strict JSON schema, so the
answer is a typed object rather than prose to be scraped -- the reference
project asked for JSON in the prompt and then dug it out with
``re.search(r"(\\{[\\s\\S]*\\})", raw)``, which makes every rule in that prompt
advisory and the parse liable to fail on a stray brace.

**Stage three** validates. This is where the model stops being trusted: every
number it returns faces the same completeness and geometry rules, and a result
that fails them is refused rather than executed with a lower confidence. See
:mod:`src.parsing.validate`.

Why the model is on the path rather than behind a deterministic parser: a regex
that reads today's formats is a regex written against today's formats. These
channels change layout without warning, and the failure mode of a rule-based
extractor meeting a new layout is not a clean miss -- it is a confident wrong
answer, because the labels it knows still match a few of the numbers. The model
is asked to confirm as well as extract precisely so that "this is not a signal"
is an answer it can give.

What the model cannot do is act. Its only output channel is a schema with no
free-text action field, everything it says is revalidated, and the result is
then sized by the risk engine and run through the gates. A fully compromised
model can at most propose a trade the operator's own rules already permit.
"""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation
from typing import Protocol

from src.config.logging import get_logger
from src.domain.enums import EntryOrderType, Language, ParserKind, Side, SignalType
from src.domain.signal import EntryZone
from src.exchanges.symbols import ALIASES
from src.observability import metrics
from src.parsing import lexicon as lex
from src.parsing.llm.port import (
    LLMBudgetExhaustedError,
    LLMProvider,
    LLMRefusedError,
    LLMUnavailableError,
)
from src.parsing.llm.prompt import (
    EXTRACTION_SCHEMA,
    PROMPT_VERSION,
    build_instruction,
    with_context,
)
from src.parsing.models import Extraction, Rejection, replace_extraction
from src.parsing.normalize import fix_leading_dot, normalize
from src.parsing.prefilter import Verdict, looks_like_signal
from src.parsing.reasons import RejectCode
from src.parsing.validate import validate

log = get_logger(__name__)

_PERSIAN = re.compile(r"[؀-ۿ]")


class CallBudget(Protocol):
    """A daily ceiling on model calls.

    A protocol rather than a class because the real one must survive a restart:
    an in-memory counter resets to zero on every deploy, which is how a "1000 a
    day" limit becomes unbounded on a bad day. The database-backed one lives in
    :mod:`src.parsing.budget`; :class:`InMemoryBudget` is for tests and the
    corpus harness, and says so.

    **Asynchronous, because the real implementation is a query.** The in-memory
    one does not need to await anything, and pays a coroutine for the privilege
    of sharing one interface with the one that does -- which is the right way
    round: the ceiling that matters is the persistent one.
    """

    async def allow(self) -> bool: ...
    async def consume(self) -> None: ...


class InMemoryBudget:
    """A per-process daily counter. Correct only until the process restarts.

    Kept for the corpus harness and the tests, where a process is the whole
    lifetime of the thing being measured and a database would be scaffolding.
    """

    def __init__(self, daily_limit: int) -> None:
        self._limit = daily_limit
        self._day = dt.datetime.now(dt.UTC).date()
        self._count = 0

    def _roll(self) -> None:
        today = dt.datetime.now(dt.UTC).date()
        if today != self._day:
            self._day, self._count = today, 0

    async def allow(self) -> bool:
        self._roll()
        return self._count < self._limit

    async def consume(self) -> None:
        self._roll()
        self._count += 1
        metrics.LLM_BUDGET_SPENT.set(self._count)

    @property
    def spent(self) -> int:
        return self._count


def language_of(text: str) -> Language:
    return Language.FA if _PERSIAN.search(text) else Language.EN


async def read_message(
    raw: str,
    *,
    provider: LLMProvider | None = None,
    fallback: LLMProvider | None = None,
    budget: CallBudget | None = None,
    examples: list[str] | None = None,
    context: list[str] | None = None,
) -> Extraction:
    """Read one message through both stages.

    ``context`` is earlier posts from the same channel that this one may be
    continuing -- see :meth:`src.parsing.worker.ParseWorker._context_for`. It is
    shown to the model and never to the prefilter: whether *this* message is
    worth a call is a question about this message.

    With no ``provider`` configured the prefilter still runs and its verdict is
    reported, but nothing is extracted -- the model is not optional in this
    design, and pretending otherwise would mean silently trading on a parse
    nobody performed.
    """
    # Before any reader sees it. A price written ".09478" reached the model and
    # came back as both readings; the deterministic reads and the prefilter get
    # the same corrected text, so every path agrees on one number.
    raw = fix_leading_dot(raw or "")
    language = language_of(raw)
    verdict = looks_like_signal(raw)

    if not verdict.passed:
        return Extraction(
            language=language,
            parser=ParserKind.REGEX,
            parser_version=PROMPT_VERSION,
            rejection=Rejection(RejectCode.PREFILTERED, verdict.reason),
        )

    if provider is None:
        return Extraction(
            language=language,
            parser=ParserKind.REGEX,
            rejection=Rejection(
                RejectCode.NO_MODEL, "passed the prefilter but no LLM is configured"
            ),
            notes=(verdict.reason,),
        )

    if budget is not None and not await budget.allow():
        return Extraction(
            language=language,
            parser=ParserKind.REGEX,
            rejection=Rejection(RejectCode.BUDGET_EXHAUSTED, "daily model budget spent"),
            notes=(verdict.reason,),
        )

    try:
        result = await _ask(provider, fallback, with_context(raw, context), examples, budget)
    except LLMBudgetExhaustedError:
        return Extraction(
            language=language,
            parser=ParserKind.REGEX,
            rejection=Rejection(RejectCode.BUDGET_EXHAUSTED, "daily model budget spent"),
        )
    except LLMRefusedError as exc:
        # 401/403: the key is wrong, revoked, or refused from this region. An
        # outage fixes itself and a refusal does not, so it gets its own code --
        # an operator seeing "llm_unavailable" waits, and waiting is exactly the
        # wrong response to a dead key.
        log.error("llm.refused", error=str(exc), version=PROMPT_VERSION)
        return Extraction(
            language=language,
            parser=ParserKind.REGEX,
            rejection=Rejection(RejectCode.LLM_REFUSED, f"provider refused the request: {exc}"),
        )
    except LLMUnavailableError as exc:
        # Deliberately *not* falling back to a rule-based guess. A signal we
        # could not read is a signal we do not trade; inventing one from
        # whichever numbers happened to match is how a confident wrong answer
        # gets placed. The owner is told instead.
        log.warning(
            "llm.unavailable", error=str(exc), retry_after=exc.retry_after, version=PROMPT_VERSION
        )
        return Extraction(
            language=language,
            parser=ParserKind.REGEX,
            rejection=Rejection(RejectCode.LLM_UNAVAILABLE, f"{type(exc).__name__}: {exc}"),
        )

    proposed = _from_payload(result.payload, raw=raw, language=language)
    proposed = replace_extraction(proposed, usage=result.usage, raw_payload=result.payload)
    if context:
        proposed = proposed.with_note(f"read together with {len(context)} earlier message(s)")
    return validate(proposed)


async def _ask(
    provider: LLMProvider,
    fallback: LLMProvider | None,
    raw: str,
    examples: list[str] | None,
    budget: CallBudget | None,
):
    """One call, plus at most one cheaper retry -- for unavailability only.

    Never retried on a *bad parse*. A second opinion from a smaller model is not
    a better one, and the reference project's six sequential calls with fifty
    seconds of sleeping between them are what this rule exists to prevent.
    """
    instruction = build_instruction(examples=examples)
    if budget is not None:
        await budget.consume()
    try:
        return await provider.extract(raw, schema=EXTRACTION_SCHEMA, instruction=instruction)
    except LLMUnavailableError:
        if fallback is None:
            raise
        if budget is not None:
            if not await budget.allow():
                raise LLMBudgetExhaustedError("budget spent before the fallback") from None
            await budget.consume()
        return await fallback.extract(raw, schema=EXTRACTION_SCHEMA, instruction=instruction)


# ---------------------------------------------------------------------------
# Reading the model's answer
# ---------------------------------------------------------------------------


def _from_payload(payload: dict[str, object], *, raw: str, language: Language) -> Extraction:
    """Turn the schema-validated payload into an :class:`Extraction`.

    Every field is treated as a proposal. Nothing here trusts a value because
    the model supplied it -- the type checks below are what stand between a
    provider returning something unexpected and a ``Decimal`` constructor
    raising in the executor.
    """
    signal_type = _signal_type(payload.get("signal_type"))
    if signal_type is SignalType.UNKNOWN:
        signal_type = _management_type(raw) or signal_type
    is_signal = payload.get("is_signal") is True
    confidence = _confidence(payload.get("confidence"))

    if not is_signal or signal_type is not SignalType.OPEN:
        return Extraction(
            signal_type=signal_type,
            symbol_raw=_symbol(payload.get("symbol")),
            confidence=confidence,
            language=language,
            parser=ParserKind.LLM,
            parser_version=PROMPT_VERSION,
            notes=("the model did not classify this as a new signal",),
        )

    entries = tuple(
        EntryZone(price=price)
        for price in (_decimal(v) for v in _list(payload.get("entries")))
        if price is not None
    )
    order_type = _entry_type(payload.get("entry_type")) or _order_type(
        raw, has_entries=bool(entries)
    )
    recovered_entry = _market_reference(raw) if order_type is EntryOrderType.MARKET else None
    if not entries and recovered_entry is not None:
        entries = (EntryZone(price=recovered_entry),)
    targets = tuple(
        price
        for price in (_decimal(v) for v in _list(payload.get("take_profits")))
        if price is not None
    )

    symbol = _symbol(payload.get("symbol"))
    model_leverage = _leverage(payload.get("leverage"))
    written = _leverage_from_text(raw)
    written_leverage = written[0] if written is not None else None
    written_is_labelled = written[1] if written is not None else False
    leverage = (
        written_leverage
        if written_leverage is not None and (written_is_labelled or model_leverage is None)
        else model_leverage
    )
    note_list: list[str] = []
    if symbol is None and (symbol := _first_line_ticker(raw)) is not None:
        note_list.append(f"coin {symbol} read from the first line")
    if recovered_entry is not None:
        note_list.append(f"market reference {recovered_entry} read from the entry line")
    if leverage is not None and leverage != model_leverage:
        note_list.append(f"leverage {leverage}x read from the message label")

    extraction = Extraction(
        signal_type=SignalType.OPEN,
        symbol_raw=symbol,
        notes=tuple(note_list),
        side=_side(payload.get("side")),
        entries=entries,
        take_profits=targets,
        stop_loss=_decimal(payload.get("stop_loss")),
        # A labelled value in the message is less ambiguous than a model's
        # arithmetic.  In production ``اهرم5×10`` came back as 50 and
        # ``LV : MAX (14) X`` came back as null, sending both through at the
        # wrong leverage.  This deterministic read does not size anything; the
        # profile and venue ceilings are still applied by ``resolve_leverage``.
        leverage=leverage,
        # The model's answer first. v2 read this off the message with a
        # keyword search, which cannot tell "Entry / Limit order (مارکت)" --
        # template text plus the channel's choice -- from a limit order, and
        # found "limit" first. The keyword search is kept for a model that
        # returned nothing.
        order_type=order_type,
        capital_pct=_capital_pct(raw),
        confidence=confidence,
        language=language,
        parser=ParserKind.LLM,
        parser_version=PROMPT_VERSION,
    )
    if _has_json_number_price(payload):
        # A missing price is the profile's default now, but a price that arrived
        # as a JSON number is a schema failure, not an absence: ``float(0.1)``
        # is already the wrong decimal before parsing starts.
        return extraction.with_rejection(
            RejectCode.BAD_PRICE,
            "a price was a JSON number, not a decimal string",
        )
    return extraction


def _has_json_number_price(payload: dict[str, object]) -> bool:
    def is_number(value: object) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    if is_number(payload.get("stop_loss")):
        return True
    return any(
        is_number(value) for key in ("entries", "take_profits") for value in _list(payload.get(key))
    )


def _decimal(value: object) -> Decimal | None:
    """A price the model returned. Strings only, and positive.

    A JSON number here means the provider ignored the schema, and
    ``float(0.1)`` is already the wrong number before parsing starts. Logged
    rather than silently coerced, because it means the schema is not being
    enforced and every other field is suspect too.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        log.warning("llm.numeric_price", got=type(value).__name__)
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = Decimal(value.strip().replace(",", ""))
    except InvalidOperation:
        return None
    return parsed if parsed > 0 and parsed.is_finite() else None


def _text(value: object) -> str | None:
    return value.strip().upper() if isinstance(value, str) and value.strip() else None


#: Decoration a channel puts around a ticker that the model sometimes keeps.
_TICKER_NOISE = re.compile(r"^[#$]+|(?:[/\s_-]*USDT?)?(?:\.P|PERP)?$", re.IGNORECASE)


def _symbol(value: object) -> str | None:
    """The ticker, without the ``$``, ``#``, ``/USDT`` or ``.P`` around it.

    The instruction asks for the bare ticker and the model usually complies;
    "$ENA" and "BASUSDT.P" still came back often enough in v2 to be worth one
    deterministic pass. A ticker that *is* only noise stays as the model said
    it, and symbol resolution refuses it downstream.
    """
    text = _text(value)
    if text is None:
        return None
    stripped = _TICKER_NOISE.sub("", text).strip()
    ticker = stripped or text
    return ALIASES.get(ticker, ticker)


#: Words a signal's first line holds that are not a coin.
_NOT_A_TICKER = frozenset(
    {
        "ENTRY",
        "ENTRIES",
        "LONG",
        "SHORT",
        "BUY",
        "SELL",
        "TP",
        "SL",
        "STOP",
        "TARGET",
        "TARGETS",
        "LEVERAGE",
        "MARKET",
        "LIMIT",
        "SIGNAL",
        "VIP",
        "SCALP",
        "SPOT",
        "FUTURES",
        "CROSS",
        "ISOLATED",
        "UPDATE",
        "NEWS",
        "ALERT",
    }
)
_TICKER_SHAPE = re.compile(r"[A-Z0-9]{1,15}")
_DECORATION = re.compile(r"[^A-Za-z0-9./\s]")


def _first_line_ticker(raw: str) -> str | None:
    """The coin, when it is alone on the first line and the model missed it.

    "HYPE / Entry 83.064 / Entry 2 83.920 / TP ... / SL 84.156" and "4 / 🟢LONG
    / Entry 0.018293 ..." came back from the model with no symbol at all, in
    both v2 and v3, and were refused as "no coin named" -- the one field every
    reader of those posts gets right. Only a line that is a single ticker-shaped
    token after its emoji are stripped; the venue refuses a coin it does not
    list, so a wrong guess costs a refusal, not a trade.
    """
    first = next((line for line in raw.splitlines() if line.strip()), "")
    token = _TICKER_NOISE.sub("", _DECORATION.sub("", first).strip().upper())
    if not _TICKER_SHAPE.fullmatch(token) or token in _NOT_A_TICKER:
        return None
    return token


def _entry_type(value: object) -> EntryOrderType | None:
    if isinstance(value, str):
        lowered = value.strip().casefold()
        if lowered == "market":
            return EntryOrderType.MARKET
        if lowered == "limit":
            return EntryOrderType.LIMIT
    return None


def _side(value: object) -> Side | None:
    if isinstance(value, str):
        lowered = value.strip().casefold()
        if lowered in {"long", "buy"}:
            return Side.LONG
        if lowered in {"short", "sell"}:
            return Side.SHORT
    return None


def _leverage(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 1 else None


def _leverage_from_text(raw: str) -> tuple[int, bool] | None:
    """An explicitly labelled leverage, or a standalone ``10x`` token.

    The model remains responsible for understanding the signal.  This only
    recovers one small, mechanically verifiable field after the model has
    classified the message as a new open signal.  A range uses its first value:
    ``5×10``/``5-10`` means the channel permits a range, and the lower end is
    the only choice that cannot silently increase risk.
    """
    standalone: int | None = None
    for match in lex.LEVERAGE_VALUE.finditer(normalize(raw)):
        labelled, bare = match.groups()
        if labelled is not None:
            # Prefer a labelled value even when an earlier ``3x`` described
            # reward-to-risk or profit rather than leverage.
            return int(labelled), True
        if bare is not None and standalone is None:
            standalone = int(bare)
    return (standalone, False) if standalone is not None else None


def _confidence(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return Decimal(0)
    clamped = min(max(float(value), 0.0), 1.0)
    return Decimal(str(round(clamped, 4)))


def _list(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def _signal_type(value: object) -> SignalType:
    if isinstance(value, str):
        try:
            return SignalType(value.strip().casefold())
        except ValueError:
            return SignalType.UNKNOWN
    return SignalType.UNKNOWN


_CLOSE_INSTRUCTION = re.compile(
    r"(?:\bclose\b[^\n]{0,24}\bposition\b|\bexit\b[^\n]{0,24}\bposition\b|"
    r"خروج\s*(?:بزن(?:ید)?|کن(?:ید)?)|پوزیشن[^\n]{0,24}ببند(?:ید)?)",
    re.IGNORECASE,
)
_REPORT_RESULT = re.compile(
    r"(?:برآیند|"
    r"\d+(?:[.,]\d+)?\s*[%٪][^\n]{0,48}(?:سو+د|پامپ|نو+ش)|"
    r"(?:سو+د|پامپ|نو+ش)[^\n]{0,48}\d+(?:[.,]\d+)?\s*[%٪])",
    re.IGNORECASE,
)


def _management_type(raw: str) -> SignalType | None:
    """Recover an unambiguous management command the model called unknown.

    This only runs after an ``unknown`` answer and intentionally recognises an
    imperative close, not a report saying that a position *was* closed.
    """
    if _CLOSE_INSTRUCTION.search(raw):
        return SignalType.CLOSE
    if _REPORT_RESULT.search(raw):
        return SignalType.REPORT
    return None


_MARKET_REFERENCE = re.compile(
    r"(?im)\bentr(?:y|ies)(?:\s+range)?\b[^\r\n]{0,32}\bmarket\b"
    r"\s*(?:[:+\-])?\s*([0-9][0-9,]*(?:\.[0-9]+)?)"
)
_IMMEDIATE_MARKET = re.compile(
    r"(?:ورود\s*(?:بزن(?:ید)?|کن(?:ید)?)|"
    r"(?:لانگ|شورت)[^\n]{0,32}بگیر(?:ید)?|"
    r"(?:long|short)[^\n]{0,24}(?:take|enter)\b)",
    re.IGNORECASE,
)


def _market_reference(raw: str) -> Decimal | None:
    """A reference written on the same entry line as ``Market``.

    The value is useful provenance even though the planner executes at the live
    price.  Keeping the match on the entry line prevents a target or analysis
    number later in the post being promoted to an entry.
    """
    match = _MARKET_REFERENCE.search(raw)
    return _decimal(match.group(1)) if match else None


def _order_type(raw: str, *, has_entries: bool = True) -> EntryOrderType | None:
    """The order type from the message's own words, when the model gave none.

    One case is decided here rather than left open: an entry *label* with no
    readable entry price ("Entry: 104/330") is a limit order whose price could
    not be read. Left as "unspecified", the validator would take a signal with
    a stop and targets and no entry for a market order -- and enter a message
    whose entry was simply garbled.
    """
    text = normalize(raw)
    if lex.LIMIT_TERM.search(text):
        return EntryOrderType.LIMIT
    if lex.MARKET_TERM.search(text):
        return EntryOrderType.MARKET
    if _IMMEDIATE_MARKET.search(text):
        return EntryOrderType.MARKET
    if not has_entries and lex.ENTRY_TERM.search(text):
        return EntryOrderType.LIMIT
    return None


def _capital_pct(raw: str) -> Decimal | None:
    match = lex.CAPITAL_PCT.search(normalize(raw))
    return Decimal(match.group(1)) if match else None


__all__ = [
    "CallBudget",
    "Extraction",
    "InMemoryBudget",
    "Rejection",
    "Verdict",
    "language_of",
    "read_message",
    "replace_extraction",
]
