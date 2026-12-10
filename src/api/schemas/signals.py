"""``/signals`` -- what arrived, what was understood, and what happened next.

The signals tab answers a question the positions tab cannot: *why is there no
trade*. A signal that was read correctly and refused by a gate looks, from the
positions list, exactly like a signal that never arrived -- and the difference
is the whole reason a person opens this screen.

So every signal carries its **outcome per account**. One message routed to two
accounts can be traded on one and denied on the other, and a single "denied"
flag would be a lie on at least one of them.

**The raw text travels with it.** Collapsed in the UI, but present: when the
parser gets something wrong, the only useful next question is what it was
looking at. Fetching it separately would mean the answer is one tap away at
exactly the moment somebody is annoyed.
"""

from __future__ import annotations

from src.api.schemas.base import Amount, ApiRequest, ApiResponse, PageParams, Timestamp
from src.domain.enums import (
    EntryOrderType,
    Language,
    ParserKind,
    Side,
    SignalType,
    TargetKind,
    TradeStatus,
)


class TargetOut(ApiResponse):
    """One take-profit the message asked for.

    ``price_hi`` is set when the message gave a *range* -- "TP1 190-195" is a
    real thing channels write, and flattening it to one number at parse time
    would throw away what was said.
    """

    seq: int
    kind: TargetKind
    price: Amount
    price_hi: Amount | None = None


class SignalOutcome(ApiResponse):
    """What one account did with this signal.

    ``deny_code`` is the stable machine name; the sentence for it comes from
    ``/meta/enums``, so the client holds no copy of the vocabulary.
    """

    account_id: int
    account_label: str
    trade_id: int | None = None
    status: TradeStatus
    deny_code: str | None = None
    #: The numbers behind the refusal -- the cap and what was already against
    #: it, the balance and what the trade needed. The code says *which* rule
    #: refused; this says how far off it was, which is the difference between
    #: "raise the cap" and "close something first". Written by the gate that
    #: refused, so its keys vary by rule and the client renders what it knows.
    deny_details: dict | None = None
    #: The refusal as a sentence with its numbers, in the caller's language --
    #: "this trade would lose 10,915 USD, 11% of the balance; the max risk per
    #: trade setting is 3%". Built on the server from the code and the details,
    #: like every other sentence the owner reads.
    deny_explanation: str | None = None
    #: What actually got placed, when something did. A routing row that says
    #: "traded" and nothing else leaves the owner to go and look it up.
    #: The leverage is the resolved value after the signal, profile and venue
    #: ceilings -- not merely what the channel requested.
    applied_leverage: int | None = None
    filled_qty: Amount | None = None
    avg_entry: Amount | None = None


class SignalSummary(ApiResponse):
    """A card in the signals list."""

    signal_id: int
    raw_message_id: int
    channel_id: int
    channel_title: str

    signal_type: SignalType
    #: The internal canonical symbol, kept for filtering.
    symbol: str | None = None
    #: The symbol in the routed venue's own spelling: ``XAUUSD`` on MT5,
    #: ``XAU/USDT`` on a crypto venue. What the card shows.
    symbol_display: str | None = None
    symbol_raw: str | None = None
    side: Side | None = None
    entry_type: EntryOrderType | None = None
    stop_loss: Amount | None = None
    leverage_hint: int | None = None
    targets: tuple[TargetOut, ...] = ()

    #: How sure the parser was. Shown, not acted on -- the gates decide.
    confidence: Amount
    parser: ParserKind
    language: Language | None = None
    #: Why the parser refused to produce a signal, when it did.
    reject_reason: str | None = None

    #: Why this signal reached no account at all, when it reached none.
    #:
    #: Different from ``reject_reason`` and they must not be conflated: that one
    #: says the parse was refused, this one says the parse was fine and the
    #: settings sent it nowhere -- the channel is off, its mode has no account,
    #: live trading is not armed. The first sends the owner to the message, the
    #: second to the settings tab.
    #:
    #: A signal with no ``outcomes`` and no code here simply has not been acted
    #: on yet.
    route_denial_code: str | None = None
    route_denial_detail: str | None = None

    #: Collapsed in the UI, and the first thing anyone opens when a parse looks
    #: wrong.
    raw_text: str | None = None
    posted_at: Timestamp | None = None
    received_at: Timestamp

    outcomes: tuple[SignalOutcome, ...] = ()


class SignalDetail(SignalSummary):
    """The card, plus what the model was asked and what it cost."""

    llm_model: str | None = None
    llm_latency_ms: int | None = None
    llm_input_tokens: int | None = None
    llm_output_tokens: int | None = None
    llm_cost_usd: Amount | None = None
    parser_version: str | None = None
    #: Exactly what came back from the model, before validation. The only place
    #: a "why did it decide that" question can actually be answered.
    raw_json: dict | None = None
    notes: str | None = None
    correlation_id: str | None = None


class SignalQuery(PageParams):
    channel_id: int | None = None
    symbol: str | None = None
    #: ``traded`` | ``denied`` | ``unparsed`` -- the three the tab filters on.
    outcome: str | None = None


class ExecuteRequest(ApiRequest):
    """Trade a signal by hand, on one account.

    Deliberately explicit about the account rather than re-running the routing
    rules: this button exists because the automatic answer was not what the
    owner wanted, so inferring the account would be inferring the very thing
    they are overriding.
    """

    account_id: int


__all__ = [
    "ExecuteRequest",
    "SignalDetail",
    "SignalOutcome",
    "SignalQuery",
    "SignalSummary",
    "TargetOut",
]
