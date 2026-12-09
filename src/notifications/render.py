"""Payload plus language in, one Telegram message out.

Three properties, each of which is the reason for a decision below.

**Nothing is read from disk while the process is running.** Jinja loads a
template the first time it is asked for one, and that first time would be inside
the dispatcher's send -- a file read on the event loop, in the middle of telling
the owner their stop was hit. :meth:`Renderer.load` compiles every template up
front, in the composition root, where a blocking read is free.

**HTML, not MarkdownV2.** Telegram's MarkdownV2 requires eighteen characters to
be backslash-escaped, and our payloads carry channel titles, exchange error
strings and symbol names. One missed dot is a 400 from the API and a message the
owner never sees. HTML has four special characters, and Jinja's autoescaping
already handles them -- so escaping is the default rather than a thing each
template has to remember.

**A template that raises must not be able to silence the system.** The last
resort is a plain message carrying the kind and the raw payload. It is ugly, and
it is strictly better than an owner who is not told their position is
unprotected because a filter got a string where it wanted a number.

Numbers are wrapped in ``<code>`` by the templates, which is not decoration:
Telegram renders a code span left-to-right, so a price keeps its digits in order
inside a right-to-left Persian sentence, and a tap copies it.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from jinja2 import (
    Environment,
    FileSystemLoader,
    StrictUndefined,
    Template,
    TemplateError,
    Undefined,
)

from src.config.logging import get_logger
from src.config.timezones import DEFAULT_TIMEZONE, resolve
from src.domain import deny
from src.domain.enums import Language, NotificationKind
from src.notifications import denials, labels
from src.notifications import format as fmt

log = get_logger(__name__)

TEMPLATE_ROOT = Path(__file__).parent / "templates"
SUFFIX = ".html.j2"

#: Telegram's own name for the markup the templates emit.
HTML = "HTML"

#: Templates that are not notifications: the bot's replies to its own commands.
#: Listed here so they are compiled and language-checked alongside the rest --
#: a missing Persian reply to ``/status`` should fail the build, not the command.
BOT_TEMPLATES: tuple[str, ...] = (
    "start",
    "help",
    "status",
    "pause_prompt",
    "paused",
    "resumed",
    "release_prompt",
    "kill_engaged",
    "kill_released",
    "close_prompt",
    "close_done",
    "entry_cancelled",
    "action_failed",
    "unknown_command",
)


class Lenient(Undefined):
    """A missing key prints as an em dash instead of stopping the message.

    The strict counterpart is what the tests use, so a template referring to a
    key no producer writes fails the build. In production the same template
    degrades to one dash rather than costing the owner the whole notification.
    """

    def __str__(self) -> str:
        return fmt.MISSING

    def __html__(self) -> str:
        return fmt.MISSING


@dataclass(frozen=True, slots=True)
class Rendered:
    """One message, ready to hand to a transport."""

    text: str
    parse_mode: str | None = HTML

    def as_plain(self) -> Rendered:
        """The same message with its markup stripped.

        The fallback for a venue that rejects our HTML: better to deliver the
        sentence without its bold than to retry the same rejection five times.
        """
        return Rendered(text=_strip_tags(self.text), parse_mode=None)


class Renderer:
    """Every owner-facing sentence in the system, compiled and ready."""

    def __init__(
        self,
        templates: dict[tuple[str, Language], Template],
        *,
        timezone: ZoneInfo,
    ) -> None:
        self._templates = templates
        self._tz = timezone

    # ------------------------------------------------------------------ build

    @classmethod
    def load(
        cls,
        *,
        timezone: str = DEFAULT_TIMEZONE,
        strict: bool = False,
        root: Path | None = None,
    ) -> Renderer:
        """Compile every template, in a synchronous context.

        Call this from the composition root, never from a coroutine: it reads
        every template file, and the whole point is that nothing else does.
        """
        root = root or TEMPLATE_ROOT
        try:
            zone = resolve(timezone)
        except Exception:
            log.error("render.unknown_timezone", timezone=timezone)
            zone, timezone = resolve(DEFAULT_TIMEZONE), DEFAULT_TIMEZONE

        env = Environment(
            loader=FileSystemLoader(root, encoding="utf-8"),
            autoescape=True,
            undefined=StrictUndefined if strict else Lenient,
            trim_blocks=True,
            lstrip_blocks=True,
            keep_trailing_newline=False,
            auto_reload=False,
        )
        renderer = cls(templates={}, timezone=zone)
        env.filters.update(renderer._filters())

        names = [kind.value for kind in NotificationKind] + list(BOT_TEMPLATES)
        compiled: dict[tuple[str, Language], Template] = {}
        for language in Language:
            for name in names:
                compiled[(name, language)] = env.get_template(f"{language.value}/{name}{SUFFIX}")
        renderer._templates = compiled
        log.debug("render.loaded", templates=len(compiled), timezone=timezone)
        return renderer

    # ---------------------------------------------------------------- render

    def notification(
        self, kind: NotificationKind, payload: dict[str, Any], *, language: Language
    ) -> Rendered:
        """One outbox row as a message."""
        # The payload is spread for readability -- ``{{ symbol }}`` rather than
        # ``{{ p.symbol }}`` in forty templates -- and kept whole as ``p``,
        # which is how a template asks whether an optional key is there at all.
        # The event is deliberately *not* called ``kind``: one producer writes a
        # payload key of that name, and a meta field that can shadow a payload
        # field is a bug waiting for the one message that carries both.
        context = {
            **payload,
            "p": payload,
            "event": kind.value,
            "title": labels.label(labels.TITLE, kind, language),
            "icon": labels.ICON.get(kind, ""),
            "lang": language.value,
        }
        try:
            return self._render(kind.value, context, language=language)
        except TemplateError as exc:
            log.error("render.failed", kind=kind.value, language=language.value, error=str(exc))
            return _fallback(kind, payload, language)

    def message(self, name: str, context: dict[str, Any], *, language: Language) -> Rendered:
        """One of the bot's own replies.

        Unlike a notification this has no fallback: it is a direct answer to a
        command the owner just sent, so a failure surfaces to the handler, which
        replies with ``action_failed`` and logs. A silent half-message in answer
        to a tap is worse than an error.
        """
        return self._render(
            name, {**context, "p": context, "lang": language.value}, language=language
        )

    def _render(self, name: str, context: dict[str, Any], *, language: Language) -> Rendered:
        template = self._templates.get((name, language))
        if template is None:  # pragma: no cover - load() compiles the full grid
            raise TemplateError(f"no template {name!r} for {language.value}")
        return Rendered(text=_telegram_safe(template.render(**context).strip()), parse_mode=HTML)

    # --------------------------------------------------------------- filters

    def _filters(self) -> dict[str, Any]:
        """The vocabulary the templates are written in.

        Deliberately small. A filter that needs an argument to be understood is
        a helper that belongs in Python, where it can be tested by name.
        """
        return {
            "num": fmt.number,
            "money": fmt.money,
            "signed": fmt.signed,
            "pct": fmt.percent,
            "side": lambda value, lang: labels.label(labels.SIDE, value, Language(lang)),
            "exit_reason": lambda value, lang: labels.label(
                labels.EXIT_REASON, value, Language(lang)
            ),
            "trade_status": lambda value, lang: labels.label(
                labels.TRADE_STATUS, value, Language(lang)
            ),
            "channel_mode": lambda value, lang: labels.label(
                labels.CHANNEL_MODE, value, Language(lang)
            ),
            "environment": lambda value, lang: labels.label(
                labels.ENVIRONMENT, value, Language(lang)
            ),
            "health": lambda value, lang: labels.label(labels.HEALTH, value, Language(lang)),
            "deny_reason": lambda value, lang: deny.label(_deny_code(value), Language(lang)),
            "deny_explain": lambda value, lang, details=None: denials.explain(
                value, details if isinstance(details, dict) else None, Language(lang)
            ),
            "when": self._when,
            "warning": _warning,
            "trail_rule": _trail_rule,
            "kill_reason": _kill_reason,
            "amendment": _amendment,
        }

    def _when(self, value: Any) -> str:
        """A timestamp in the owner's own clock.

        Gregorian, and stated in the owner's zone rather than UTC. A Persian
        calendar would be friendlier and is a dependency and a conversion this
        phase does not need; the exchange, the logs and the API all speak
        Gregorian, and a message the owner cannot line up against those is worse
        than one in a familiar calendar.
        """
        moment = value if isinstance(value, dt.datetime) else _parse_moment(value)
        if moment is None:
            return fmt.MISSING
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=dt.UTC)
        return moment.astimezone(self._tz).strftime("%Y-%m-%d %H:%M")


#: The planner's warnings, which it writes in English for the log, said again
#: in Persian for the owner. They reached a Persian chat verbatim -- "size
#: reduced from 2.1453 to 1.3375 to fit free margin" under "سفارش ثبت شد".
_WARNINGS_FA: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"^leverage capped from (\S+)x to (\S+)x$"),
        "اهرم از {0}x به {1}x محدود شد",
    ),
    (
        re.compile(r"^no stop in the signal; using the profile's (\S+)%$"),
        "سیگنال حد ضرر نداشت؛ {0}٪ پروفایل به‌کار رفت",
    ),
    (
        re.compile(r"^entry (\S+) dropped: its share was below the venue minimum$"),
        "ورود {0} کنار گذاشته شد: سهمش کمتر از حداقل مقصد معامله بود",
    ),
    (
        re.compile(r"^size reduced from (\S+) to (\S+) to fit free margin$"),
        "حجم از {0} به {1} کم شد تا در مارجین آزاد جا شود",
    ),
    (
        re.compile(r"^the signal carries no take-profit; the position runs to its stop$"),
        "سیگنال حد سود ندارد؛ پوزیشن تا حد ضرر باز می‌ماند",
    ),
    (
        re.compile(r"^(\d+) target\(s\) already reached at the entry; dropped$"),
        "{0} هدف قبلاً از ورود گذشته بود؛ حذف شد",
    ),
    (
        re.compile(r"^every target is already behind the entry; the position runs to its stop$"),
        "همه‌ی هدف‌ها از ورود گذشته‌اند؛ پوزیشن تا حد ضرر باز می‌ماند",
    ),
    (
        re.compile(r"^(\d+) target\(s\) merged onto a shared tick$"),
        "{0} هدف روی یک قیمت یکی شد",
    ),
    (
        re.compile(
            r"^(\d+) target\(s\) dropped: the position is too small to split this many ways$"
        ),
        "{0} هدف کنار گذاشته شد: پوزیشن برای این تعداد تقسیم کوچک است",
    ),
)


def _warning(value: Any, lang: str) -> str:
    """One planner warning in the owner's language; unknown ones pass through."""
    text = str(value)
    if Language(lang) is not Language.FA:
        return text
    for pattern, sentence in _WARNINGS_FA:
        if match := pattern.match(text):
            numbers = [_plain_number(group) for group in match.groups()]
            return sentence.format(*numbers)
    return text


_TRAIL_RULE = re.compile(r"^tp\d+:sl_to_(entry|tp(\d+))$")


def _trail_rule(value: Any, lang: str) -> str:
    """The trailing rule that fired, as words rather than its id.

    The id went into the Persian chat verbatim -- "قاعده: tp2:sl_to_tp1" --
    which is a config key, not a sentence. Only two rule kinds exist
    (``domain/brackets._apply_rule``); anything else prints as it came.
    """
    text = str(value)
    match = _TRAIL_RULE.match(text)
    if match is None:
        return text
    persian = Language(lang) is Language.FA
    if match.group(1) == "entry":
        return "حد ضرر به نقطه‌ی ورود" if persian else "stop to entry"
    target = match.group(2)
    return f"حد ضرر به هدف {target}" if persian else f"stop to target {target}"


#: Why the kill switch is on, as each place that engages it writes it.
_KILL_REASONS: dict[str, tuple[str, str]] = {
    "engaged from the Mini App": ("از پنل", "from the panel"),
    "engaged from the bot": ("از ربات", "from the bot"),
    "engaged from the command line": ("از خط فرمان", "from the command line"),
}
_CRITICAL_TASK = re.compile(r"^critical task keeps failing: (.+)$")


#: The amender's lines, which it writes in English for the log.
_AMENDMENTS_FA: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^#(\d+): stop (\S+) -> (\S+)$"), "#{0}: حد ضرر از {1} به {2}"),
    (
        re.compile(r"^#(\d+): wider stop (\S+) not applied; the position was sized for (\S+)$"),
        "#{0}: حد ضرر دورتر ({1}) اعمال نشد؛ حجم پوزیشن برای {2} محاسبه شده بود",
    ),
    (re.compile(r"^#(\d+): stop not moved \((.*)\)$"), "#{0}: حد ضرر جابه‌جا نشد ({1})"),
    (re.compile(r"^#(\d+): targets (.+) -> (.+)$"), "#{0}: اهداف از {1} به {2}"),
    (
        re.compile(r"^#(\d+): targets not changed; the edit has (\d+) left, the position (\d+)$"),
        "#{0}: اهداف عوض نشد؛ ویرایش {1} هدف دارد و پوزیشن {2}",
    ),
    (
        re.compile(r"^#(\d+): resting entry withdrawn, re-planned$"),
        "#{0}: سفارش ورودِ قبلی لغو شد و سیگنال ویرایش‌شده از نو ثبت می‌شود",
    ),
    (
        re.compile(r"^#(\d+): the profile ignores edits$"),
        "#{0}: تنظیمات، ویرایش‌ها را نادیده می‌گیرد",
    ),
    (
        re.compile(r"^#(\d+): the edit changed the coin or direction$"),
        "#{0}: ویرایش، ارز یا جهت را عوض کرده بود؛ به معامله دست زده نشد",
    ),
)


def _amendment(value: Any, lang: str) -> str:
    text = str(value)
    if lang != Language.FA.value:
        return text
    for pattern, template in _AMENDMENTS_FA:
        match = pattern.match(text)
        if match:
            return template.format(*match.groups())
    return text


def _kill_reason(value: Any, lang: str) -> str:
    """The kill switch's reason in the owner's words; a typed reason passes through.

    The confirmation `/resume` asks for read "دلیل: engaged from the bot" in a
    Persian chat on 2026-09-14 -- the template translated only the Mini App's
    reason, and the bot, the supervisor and the script each write their own.
    """
    text = str(value)
    persian = Language(lang) is Language.FA
    known = _KILL_REASONS.get(text)
    if known is not None:
        return known[0] if persian else known[1]
    if match := _CRITICAL_TASK.match(text):
        task = match.group(1)
        if persian:
            return f"یک بخش حیاتی ربات پشت سر هم از کار افتاد ({task})"
        return f"a critical part of the bot kept failing ({task})"
    return text


def _plain_number(raw: str) -> str:
    """``2.145300000000000000`` as ``2.1453``: the planner prints Decimals raw."""
    try:
        number = Decimal(raw)
    except InvalidOperation:
        return raw
    return f"{number.normalize():f}"


def _deny_code(value: Any) -> deny.DenyCode:
    try:
        return deny.DenyCode(str(value))
    except ValueError:
        return deny.DenyCode.GATE_ERROR


def _parse_moment(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError:
        return None


def _fallback(kind: NotificationKind, payload: dict[str, Any], language: Language) -> Rendered:
    """The message that gets sent when the message could not be built.

    Everything about it is deliberate: the kind, so the owner knows what class
    of event this was; the payload, because at this point the raw facts are the
    only facts we still have; and plain text, because whatever broke may well
    have been the markup.
    """
    title = labels.label(labels.TITLE, kind, language)
    lines = [f"{labels.ICON.get(kind, '')} {title} [{kind.value}]".strip()]
    lines += [f"{key}: {value}" for key, value in sorted(payload.items())]
    return Rendered(text="\n".join(lines), parse_mode=None)


def _telegram_safe(text: str) -> str:
    """Reconcile Jinja's escaping with Telegram's much smaller HTML dialect.

    Jinja escapes a double quote as ``&#34;`` and an apostrophe as ``&#39;``.
    Telegram's parser documents four entities -- ``&lt;``, ``&gt;``, ``&amp;``
    and ``&quot;`` -- and shows anything else literally, so an exchange error
    message quoting its own JSON would arrive full of ``&#34;``. The quote
    becomes the entity Telegram knows; the apostrophe needs no escaping at all
    in HTML text and goes back to being an apostrophe.
    """
    return text.replace("&#34;", "&quot;").replace("&#39;", "'")


def _strip_tags(text: str) -> str:
    """Remove HTML tags without a parser.

    The templates emit a closed set of tags -- b, i, code, pre, a -- and this
    only ever runs on our own rendered output, so the general case does not
    arise. Entities are turned back into their characters afterwards, or the
    plain-text fallback would show ``&amp;`` where the owner wrote ``&``.
    """
    out: list[str] = []
    depth = 0
    for char in text:
        if char == "<":
            depth += 1
        elif char == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(char)
    stripped = "".join(out)
    for entity, char in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&#39;", "'")):
        stripped = stripped.replace(entity, char)
    return stripped.replace("&amp;", "&")


__all__ = ["BOT_TEMPLATES", "HTML", "TEMPLATE_ROOT", "Lenient", "Rendered", "Renderer"]
