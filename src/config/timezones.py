"""Timezones, resolved off the event loop and checked before they are needed.

``ZoneInfo("Asia/Tehran")`` looks like a constructor and is a file read. Python
caches the result globally by key, so it is one read per zone per process --
but that one read happens wherever the zone is first mentioned, and in this
system the first mention was inside the executor's decision, on the event loop,
holding a database lock.

Two things follow, and this module is both of them.

**A warm cache, filled deliberately.** :func:`ensure` resolves a zone in a
thread, so nothing blocks the loop. The composition root calls it for every
timezone the owner's risk profiles use, before any signal can arrive; the
executor calls it again for the profile it is about to act on, before it takes
the lock. After that :func:`resolve` is a dictionary lookup and the gates can
stay pure and synchronous, which is what lets them be tested with values.

**A failure that is loud and early.** Phase 3 found this the expensive way: a
first draft of the trade-window gate fell back to UTC when the zone would not
resolve, which looked defensive. There is no system timezone database on
Windows or on a slim container image, so ``Asia/Tehran`` raised, the fallback
ran every trading window 3.5 hours early, and nothing reported an error.
``tzdata`` is a dependency now, and a zone that still will not resolve raises
here -- at startup, naming the profile -- rather than at the moment a trade is
being decided.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from collections.abc import Iterable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from src.config.logging import get_logger

log = get_logger(__name__)

#: The default for every risk profile, and the owner's own clock.
DEFAULT_TIMEZONE = "Asia/Tehran"


class UnknownTimezoneError(ValueError):
    """A configured timezone the installed database does not have.

    Its own type so a caller can tell "this profile is misconfigured" from "the
    timezone database is missing", which are different problems with different
    fixes -- one is a settings edit, the other is a deployment one.
    """


def resolve(name: str) -> ZoneInfo:
    """The zone for ``name``. Synchronous, and warm after the first call.

    Called from the gates, which are pure and may not await. Raises rather than
    falling back to UTC: a check that cannot be evaluated has not passed, and
    the gate runner turns the exception into a denial.
    """
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise UnknownTimezoneError(
            f"{name!r} is not a timezone this installation knows. "
            "The `tzdata` package provides the database; a slim container or a "
            "Windows host has none of its own."
        ) from exc


async def ensure(name: str) -> ZoneInfo:
    """Resolve a zone without blocking the loop.

    Used before entering the executor's lock, and by the startup warm-up. Once
    resolved the zone is cached inside :mod:`zoneinfo` for the life of the
    process, so this costs a thread hop exactly once per timezone.
    """
    return await asyncio.to_thread(resolve, name)


async def warm(names: Iterable[str]) -> dict[str, str]:
    """Pre-resolve every zone the system is configured to use.

    Returns the ones that failed, keyed by name, so the caller can report them
    all at once instead of discovering them one trade at a time. Deliberately
    does not raise: one profile with a typo should be reported, not stop the
    process from managing the positions the other profiles opened.
    """
    problems: dict[str, str] = {}
    for name in {DEFAULT_TIMEZONE, *names}:
        try:
            await ensure(name)
        except UnknownTimezoneError as exc:
            problems[name] = str(exc)
            log.error("timezone.unresolvable", timezone=name, error=str(exc))
    if not problems:
        log.debug("timezone.warmed", count=len({DEFAULT_TIMEZONE, *names}))
    return problems


def local_date(moment: dt.datetime, name: str) -> dt.date:
    """The calendar date at ``moment`` in ``name``'s zone.

    ``daily_stat.stat_date`` is this, not UTC's date, so a daily loss limit
    resets at the owner's midnight. The gates compute their window from the same
    function, and they must agree about which day it is or the counters get
    written to a row the gates never read.
    """
    return moment.astimezone(resolve(name)).date()


__all__ = [
    "DEFAULT_TIMEZONE",
    "UnknownTimezoneError",
    "ensure",
    "local_date",
    "resolve",
    "warm",
]
