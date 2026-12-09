"""Why a message never became a signal -- as a stable code, in both languages.

This is the parser's half of a vocabulary the gates already had. ``deny.LABELS``
says why a *signal* was not traded; these say why there was no signal to trade in
the first place, and until now they were written to ``parsed_signal.reject_reason``
and shown to nobody.

That gap had a cost worth recording. Every rejection in
:func:`src.parsing.extract.read_message` is labelled ``ParserKind.REGEX`` -- the
model never ran, so the parse is not the model's -- and a rejected signal carries
no entry, no stop and no targets, because nothing was read. The signals screen
drew both of those facts and drew the wrong conclusion: the card said *Pattern*
and the chart, handed three empty numbers, said **"this signal's geometry is not
valid"**. The owner's reading of that is "the bot cannot do arithmetic", when the
truth was "the model was unreachable and nothing here was ever parsed".

So: one code per refusal, words for each, served through ``/meta/enums`` like
every other enum the client renders. The two questions the owner actually has --
*is this my signal's fault or the bot's* -- are the two groups below.

:data:`OURS` is the important half. A code in it means the message was never
read, so the message is not the thing to fix, and a signal in that state is worth
sending again once the cause is dealt with. The Mini App uses it to choose
between "this signal is malformed" and "the bot could not read it", which are
different sentences pointing at different screens.
"""

from __future__ import annotations

from enum import StrEnum

from src.domain.enums import Language


class RejectCode(StrEnum):
    """Every reason a message does not become a tradable signal."""

    # -- the bot's side: nothing was read ----------------------------------
    #: Stage one dropped it as chat, advertising, or a caption with no numbers.
    PREFILTERED = "prefiltered"
    #: No model is configured at all -- no key, or none that could be built.
    NO_MODEL = "no_model"
    #: The daily call ceiling was already spent.
    BUDGET_EXHAUSTED = "budget_exhausted"
    #: 401/403. The key is wrong, revoked, or refused from this address.
    LLM_REFUSED = "llm_refused"
    #: Timeouts, connection failures, rate limits: every model was unreachable.
    LLM_UNAVAILABLE = "llm_unavailable"

    # -- the message's side: read, and incomplete --------------------------
    NO_SYMBOL = "no_symbol"
    NO_SIDE = "no_side"
    NO_STOP = "no_stop"
    NO_ENTRY = "no_entry"
    BAD_LEVERAGE = "bad_leverage"
    #: The model returned a price as a JSON number instead of a decimal string.
    BAD_PRICE = "bad_price"

    # -- the message's side: read, and self-contradictory ------------------
    STOP_WRONG_SIDE = "stop_wrong_side"
    TARGET_WRONG_SIDE = "target_wrong_side"
    ENTRY_PAST_STOP = "entry_past_stop"


#: The codes that mean *the bot never read the message*.
#:
#: Load-bearing rather than descriptive: a signal rejected for one of these is
#: not a bad signal, and telling the owner their message was malformed when the
#: model was simply unreachable sends them to edit something that is already
#: correct. Resending works for these and for nothing else.
OURS: frozenset[RejectCode] = frozenset(
    {
        RejectCode.PREFILTERED,
        RejectCode.NO_MODEL,
        RejectCode.BUDGET_EXHAUSTED,
        RejectCode.LLM_REFUSED,
        RejectCode.LLM_UNAVAILABLE,
    }
)


#: Persian first, because the owner reads Persian.
#:
#: Each one names the thing to change. "Rejected" is true and useless; "no model
#: answered -- check the Models screen" is a sentence with a next step in it.
LABELS: dict[RejectCode, dict[Language, str]] = {
    RejectCode.PREFILTERED: {
        Language.FA: "این پیام سیگنال نبود و برای خواندن به مدل فرستاده نشد",
        Language.EN: "Not a signal; it was not worth a model call",
    },
    RejectCode.NO_MODEL: {
        Language.FA: "هیچ مدلی تنظیم نشده. از صفحه‌ی «مدل‌ها» یک مدل اضافه کنید",
        Language.EN: "No model is configured. Add one on the Models screen",
    },
    RejectCode.BUDGET_EXHAUSTED: {
        Language.FA: "سقف روزانه‌ی فراخوانی مدل تمام شده است",
        Language.EN: "The daily model call limit is spent",
    },
    RejectCode.LLM_REFUSED: {
        Language.FA: "مدل درخواست را رد کرد — کلید نامعتبر است یا از این سرور پذیرفته نمی‌شود",
        Language.EN: "The model refused the request -- the key is invalid or blocked from here",
    },
    RejectCode.LLM_UNAVAILABLE: {
        Language.FA: "هیچ‌کدام از مدل‌ها در دسترس نبودند؛ پیام خوانده نشد",
        Language.EN: "No model was reachable, so the message was never read",
    },
    RejectCode.NO_SYMBOL: {
        Language.FA: "در پیام نام هیچ ارزی نیامده بود",
        Language.EN: "The message named no coin",
    },
    RejectCode.NO_SIDE: {
        Language.FA: "جهت معامله (خرید یا فروش) در پیام مشخص نبود",
        Language.EN: "The message did not state a direction",
    },
    RejectCode.NO_STOP: {
        Language.FA: "پیام حد ضرر نداشت",
        Language.EN: "The message had no stop price",
    },
    RejectCode.NO_ENTRY: {
        Language.FA: "نه قیمت ورود داشت و نه ورود به قیمت بازار بود",
        Language.EN: "No entry price, and not a market order",
    },
    RejectCode.BAD_LEVERAGE: {
        Language.FA: "اهرم خواسته‌شده خارج از محدوده‌ی معقول است",
        Language.EN: "The requested leverage is out of range",
    },
    RejectCode.BAD_PRICE: {
        Language.FA: "قیمت در پاسخ مدل عدد اعشاری بود، نه رشته‌ی دقیق؛ سیگنال رد شد",
        Language.EN: "A price came back as a JSON number instead of an exact decimal string",
    },
    RejectCode.STOP_WRONG_SIDE: {
        Language.FA: "حد ضرر در سمت اشتباه ورود است",
        Language.EN: "The stop sits on the wrong side of the entry",
    },
    RejectCode.TARGET_WRONG_SIDE: {
        Language.FA: "یکی از هدف‌ها در سمت اشتباه ورود است",
        Language.EN: "A target sits on the wrong side of the entry",
    },
    RejectCode.ENTRY_PAST_STOP: {
        Language.FA: "یکی از پله‌های ورود آن‌سوی حد ضرر است",
        Language.EN: "A rung of the entry ladder sits past the stop",
    },
}


__all__ = ["LABELS", "OURS", "RejectCode"]
