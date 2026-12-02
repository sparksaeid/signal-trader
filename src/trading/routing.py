"""Where a channel's signals go, and under what settings.

    routing row  ->  channel  ->  owner defaults        (most specific wins)

``NULL`` means *inherit*, not *unset*. A channel the owner has never touched
stores nothing at all and resolves entirely from the defaults row, so changing a
default moves every channel that has not opted out -- which is what the word
default means. The reference project copied its defaults onto each channel at
insert time instead, and paid for it twice: changing a default afterwards moved
nothing, and no code could tell *"the owner chose 5x"* from *"5x was the default
that day"*, which makes "reset this channel" impossible to implement.

**This module is the only thing allowed to read those nullable columns.**
Everything else takes a :class:`ResolvedRoute`, in which nothing is optional.
That boundary is not tidiness. Once ``NULL`` means inherit, the obvious guard
stops working::

    settings.get("size_multiplier", 1)      # wrong

``dict.get`` defaults on a *missing key*; a SQL NULL arrives as a key that is
present and holds ``None``. The reference does exactly this at
``monitor.py:150`` and reaches ``None / 100`` on the trade path. A resolver that
returns a total object makes the mistake unavailable.

**Mode selects an account, not a behaviour.** ``MONITORING`` resolves to the
demo account and ``TRADING`` to the live one; the executor is identical either
way. Nothing here simulates anything.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from src.domain.enums import ChannelMode

ONE = Decimal(1)


class ChannelRouting(Protocol):
    """The routing columns of a channel row, structurally.

    A Protocol so the resolver can be tested with plain values and never needs a
    database, a session or a fixture.
    """

    id: int
    mode: ChannelMode | None
    monitoring_account_id: int | None
    trading_account_id: int | None
    risk_profile_id: int | None
    #: ``None`` inherits the owner default. Whether a signal similar to one
    #: already holding this symbol's slot opens a second position or is denied.
    allow_parallel_same_symbol: bool | None


class OwnerRouting(Protocol):
    default_channel_mode: ChannelMode
    monitoring_account_id: int | None
    trading_account_id: int | None
    default_risk_profile_id: int | None
    default_size_multiplier: Decimal
    allow_parallel_same_symbol: bool


class RoutingOverride(Protocol):
    """A per-(channel, account) row: the most specific level of the chain."""

    exchange_account_id: int
    is_enabled: bool
    risk_profile_id: int | None
    size_multiplier: Decimal
    invert_side: bool


@dataclass(frozen=True, slots=True)
class ResolvedRoute:
    """Where one channel's next signal goes. Nothing here is optional."""

    channel_id: int
    mode: ChannelMode
    exchange_account_id: int
    size_multiplier: Decimal
    invert_side: bool
    #: Still nullable, because "no profile" is a real state the risk engine
    #: handles by falling back to its own defaults. Unlike the columns above,
    #: this ``None`` means none rather than inherit -- the inheriting was done.
    risk_profile_id: int | None
    #: Whether a signal similar to one already holding a slot trades anyway.
    #: Resolved here so nothing downstream ever sees the nullable columns.
    allow_parallel_same_symbol: bool

    @property
    def is_live(self) -> bool:
        return self.mode is ChannelMode.TRADING


@dataclass(frozen=True, slots=True)
class RouteDenial:
    """Why this channel's signals cannot be placed anywhere."""

    code: str
    detail: str


#: The words for each code, beside the code that produces them.
#:
#: Here rather than in ``notifications/labels.py`` because these are not
#: notifications and not ``DenyCode`` members -- they are this module's own
#: vocabulary, and keeping them next to the ``RouteDenial`` calls is what stops a
#: new code from shipping without words. ``/meta/enums`` serves them as
#: ``route_denial``, in both languages, like every other enum the client renders.
#:
#: Each one names the switch to throw. "No route" is true and useless; "this
#: channel is in monitoring mode and no demo account is chosen" is a sentence the
#: owner can act on without being told where to look.
DENIAL_LABELS: dict[str, tuple[str, str]] = {
    "no_channel": (
        "این کانال دیگر در فهرست شما نیست.",
        "This channel is no longer in your list.",
    ),
    "channel_disabled": (
        "این کانال خاموش است. از تنظیمات روشنش کنید.",
        "The channel is switched off. Turn it on from its settings.",
    ),
    "no_account_for_mode": (
        "برای حالت این کانال هیچ حسابی انتخاب نشده. روی کانال بزنید و حساب را انتخاب کنید.",
        "No account is chosen for this channel's mode. Open the channel and pick one.",
    ),
    "routing_disabled": (
        "مسیر این کانال به آن حساب خاموش است.",
        "This channel's route to that account is switched off.",
    ),
    "live_not_armed": (
        "این کانال روی حساب واقعی معامله می‌کند و «معامله‌ی واقعی» مسلح نیست.",
        "This channel trades on a live account and live trading is not armed.",
    ),
    "subscription_inactive": (
        "اشتراک شما فعال نیست؛ سیگنال جدید معامله نمی‌شود ولی حد ضررها سر جایشان هستند.",
        "Your subscription is not active; new signals are not traded, but existing stops remain.",
    ),
    "bridge_unavailable": (
        "ترمینال متاتریدر این حساب در دسترس نیست؛ معامله جدید باز نمی‌شود.",
        "This account's MetaTrader terminal is unavailable; no new position is opened.",
    ),
    # -- the destination resolved, and the trade still never started ---------
    #
    # Everything below happens *after* routing succeeds, and until they were
    # written down they were the largest silent class in the system: the
    # executor returned an `ExecutionOutcome` that no trade row backs, so the
    # signals card -- which reads outcomes off trade rows -- had nothing at all
    # to draw and fell back to "not acted on yet". Seven `_skipped` sites and
    # two raises, all of them ending in a log line the owner cannot read.
    "account_unavailable": (
        "حساب مقصد در دسترس نبود. وضعیت حساب را در تنظیمات ببینید.",
        "The destination account could not be used. Check its status in settings.",
    ),
    "venue_unreachable": (
        "صرافی پاسخ نداد، پس چیزی سفارش داده نشد.",
        "The venue did not answer, so nothing was ordered.",
    ),
    "execution_error": (
        "هنگام اجرای این سیگنال خطایی رخ داد. برای جزئیات لاگ سرور را ببینید.",
        "Something went wrong while executing this signal. The server log has the detail.",
    ),
    # -- an edited message whose earlier revision already traded ------------
    "edit_applied": (
        "این پیام ویرایشِ سیگنالی بود که قبلاً معامله شده؛ معامله با ویرایش هماهنگ شد.",
        "An edit of a signal already traded; the trade was changed to match.",
    ),
    "edit_ignored": (
        "این پیام ویرایشِ سیگنالی بود که قبلاً معامله شده؛ تغییری لازم نبود یا ممکن نبود.",
        "An edit of a signal already traded; nothing needed or could be changed.",
    ),
    "not_actionable": (
        "این سیگنال به یک معامله‌ی قابل اجرا تبدیل نشد.",
        "This signal did not become an executable trade.",
    ),
}


def resolve_mode(channel: ChannelRouting, defaults: OwnerRouting) -> ChannelMode:
    """The channel's own mode, or the owner's default for new channels."""
    return channel.mode if channel.mode is not None else defaults.default_channel_mode


def resolve_parallel(channel: ChannelRouting, defaults: OwnerRouting) -> bool:
    """The parallel-position switch, from the chain: channel first, then owner.

    Read-shaped twin of :func:`resolve_mode` for the read model -- the trade
    path takes the value off :class:`ResolvedRoute`, which :func:`resolve_route`
    resolved by the same rule.
    """
    if channel.allow_parallel_same_symbol is not None:
        return channel.allow_parallel_same_symbol
    return defaults.allow_parallel_same_symbol


def resolve_account(
    channel: ChannelRouting, defaults: OwnerRouting, mode: ChannelMode
) -> int | None:
    """Which account this mode routes to: the channel's override, else the default."""
    if mode is ChannelMode.TRADING:
        return channel.trading_account_id or defaults.trading_account_id
    return channel.monitoring_account_id or defaults.monitoring_account_id


def resolve_route(
    *,
    channel: ChannelRouting,
    defaults: OwnerRouting,
    override: RoutingOverride | None = None,
    live_armed: bool = False,
    live_account_ids: Collection[int] = (),
) -> ResolvedRoute | RouteDenial:
    """Resolve one channel to one destination, or say why it has none.

    ``override`` is the routing row for the resolved account, when one exists.
    It is looked up *after* the account is known, because the account is what it
    is keyed by -- resolving the other way round would let a stale row for an
    account the channel no longer uses decide where the trade goes.

    ``live_armed`` is the owner's arm, and it **refuses rather than downgrades**.
    A trading channel with the arm off routes nowhere at all -- not to the demo
    account, which is the tempting answer and the wrong one. Quietly sending a
    trade somewhere other than where the owner pointed it produces fills they did
    not ask for on an account they were not watching, and the next signal from
    the same channel would do the same. Refusing is legible: nothing happened,
    and the reason says which switch to throw.

    ``live_account_ids`` closes the hole the mode test alone leaves open. The arm
    exists to gate *real money*, and the mode is only a label for which of the
    owner's two account slots to read. Nothing stops a monitoring channel's slot
    from holding a live account -- the accounts screen will happily put one
    there -- and until this argument existed, that combination placed real orders
    with the arm switched off. So the arm is required when the mode says trading
    **or** when the destination is an account on a real venue, and an account
    whose environment could not be determined counts as real. Demo destinations
    are untouched either way, which is the whole point of having two.
    """
    mode = resolve_mode(channel, defaults)

    if mode is ChannelMode.TRADING and not live_armed:
        return RouteDenial(
            "live_not_armed",
            "this channel trades on a live account and live trading is not armed",
        )

    account_id = resolve_account(channel, defaults, mode)

    if account_id is not None and account_id in live_account_ids and not live_armed:
        return RouteDenial(
            "live_not_armed",
            f"account {account_id} is a live account and live trading is not armed",
        )

    if account_id is None:
        # Fail closed, and be specific about which half is missing. Never
        # substitute the other mode's account: promoting a monitoring channel to
        # the live account because no demo account was configured is the exact
        # accident this whole design exists to prevent.
        return RouteDenial(
            "no_account_for_mode",
            f"channel is in {mode.value} mode and no {mode.value} account is configured",
        )

    if override is not None and not override.is_enabled:
        return RouteDenial(
            "routing_disabled",
            f"routing for this channel on account {account_id} is switched off",
        )

    return ResolvedRoute(
        channel_id=channel.id,
        mode=mode,
        exchange_account_id=account_id,
        # Most specific wins, and it *replaces* rather than compounds. Two
        # multipliers that silently multiply is how a 0.5 and a 0.5 become a
        # quarter-size position nobody asked for.
        size_multiplier=(
            override.size_multiplier if override is not None else defaults.default_size_multiplier
        ),
        invert_side=override.invert_side if override is not None else False,
        risk_profile_id=_first_not_none(
            override.risk_profile_id if override is not None else None,
            channel.risk_profile_id,
            defaults.default_risk_profile_id,
        ),
        allow_parallel_same_symbol=(
            channel.allow_parallel_same_symbol
            if channel.allow_parallel_same_symbol is not None
            else defaults.allow_parallel_same_symbol
        ),
    )


def _first_not_none(*values: int | None) -> int | None:
    """The chain itself, written once.

    ``or`` would be wrong here even though it reads the same: a legitimate id of
    ``0`` would fall through to the next level. No such id exists today, which
    is exactly why this would survive review and fail later.
    """
    for value in values:
        if value is not None:
            return value
    return None


__all__ = [
    "ChannelRouting",
    "OwnerRouting",
    "ResolvedRoute",
    "RouteDenial",
    "RoutingOverride",
    "resolve_account",
    "resolve_mode",
    "resolve_parallel",
    "resolve_route",
]
