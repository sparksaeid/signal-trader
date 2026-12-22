"""``/channels``, ``/routes`` and ``/risk-profiles`` -- the settings tab's data.

**A channel's mode is resolved, not stored.** ``channel.mode`` is nullable and
means "inherit"; the effective answer comes from the owner's defaults underneath
it, which is why :class:`ChannelOut` carries both. A screen that showed only the
column would say ``null`` where the owner needs to read ``monitoring``, and a
screen that showed only the resolved value would make "inherit" impossible to
express.

**The routing matrix is its own resource.** One signal produces one trade per
enabled routing row, so channel × account is genuinely a table rather than a
field on either side -- and making it explicit is what stops "every account
trades every channel" from being an accident nobody chose.

**A risk profile is large and that is not accidental.** Forty-odd fields,
because every one of them is a rule the owner is entitled to set and the
alternative is a constant somewhere they cannot reach. The client groups them;
the server sends them flat.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from src.api.schemas.base import Amount, ApiRequest, ApiResponse, Timestamp
from src.domain.enums import (
    ChannelKind,
    ChannelMode,
    EntryMode,
    EntryOrderType,
    Language,
    LeverageMode,
    MarginMode,
    OnEdit,
    OnInsufficientMargin,
    OnUnprotected,
    RiskMode,
    SideFilter,
)


class ChannelOut(ApiResponse):
    """One watched channel."""

    channel_id: int
    tg_chat_id: int
    title: str
    username: str | None = None
    kind: ChannelKind
    is_private: bool = False
    is_enabled: bool = True
    language: Language

    #: What the row says. ``None`` means "inherit from the owner's default",
    #: which is a real choice and has to stay expressible.
    mode: ChannelMode | None = None
    #: What that resolves to once the defaults underneath are applied. This is
    #: the one the owner is actually asking about.
    effective_mode: ChannelMode
    risk_profile_id: int | None = None
    monitoring_account_id: int | None = None
    trading_account_id: int | None = None
    #: The row's own switch, ``None`` = inherit, and what it resolves to.
    allow_parallel_same_symbol: bool | None = None
    effective_allow_parallel_same_symbol: bool = False

    messages_seen: int = 0
    signals_parsed: int = 0
    created_at: Timestamp


class ChannelUpdate(ApiRequest):
    """Everything about a channel except which chat it is."""

    title: str | None = None
    is_enabled: bool | None = None
    language: Language | None = None
    mode: ChannelMode | None = None
    risk_profile_id: int | None = None
    monitoring_account_id: int | None = None
    trading_account_id: int | None = None
    #: Whether similar signals open parallel positions. ``None`` inherits the
    #: owner default; the resolved value rides beside it.
    allow_parallel_same_symbol: bool | None = None


class DialogOut(ApiResponse):
    """A chat the owner's Telegram account can see.

    The tap-to-add list. Typing a username is the fallback, not the route: it
    invites typos, and a private channel has no username to type -- but it *is*
    in this list, because the userbot is already a member.
    """

    tg_chat_id: int
    title: str
    username: str | None = None
    kind: ChannelKind
    is_private: bool = False
    #: Already watched. Shown rather than filtered out, so the list the owner
    #: sees matches the list in their Telegram.
    already_added: bool = False


class ChannelCreate(ApiRequest):
    tg_chat_id: int
    title: str | None = None
    mode: ChannelMode | None = None


class RouteOut(ApiResponse):
    """One cell of the channel × account matrix."""

    route_id: int
    channel_id: int
    account_id: int
    account_label: str
    is_enabled: bool = True
    risk_profile_id: int | None = None
    size_multiplier: Amount
    #: Trade the opposite side. Rare, deliberate, and worth its own flag rather
    #: than a comment in a profile name.
    invert_side: bool = False


class RouteUpsert(ApiRequest):
    channel_id: int
    account_id: int
    is_enabled: bool = True
    risk_profile_id: int | None = None
    size_multiplier: Amount | None = None
    invert_side: bool | None = None


class NotificationPrefs(ApiResponse):
    """Which notifications the owner gets, and which they may switch off.

    **Both lists travel.** ``silenceable`` is the server's answer to "what can I
    turn off", so the screen renders a switch only where there is one -- rather
    than showing a toggle for an unprotected position and quietly ignoring it,
    which is the worse of the two ways to get this wrong.

    ``muted`` is what is currently off. Off rather than on, so a kind added in a
    later version is delivered by default instead of arriving pre-silenced for
    everyone already running.
    """

    muted: tuple[str, ...] = ()
    silenceable: tuple[str, ...] = ()


class NotificationPrefsUpdate(ApiRequest):
    """The complete set of muted kinds.

    A whole list rather than one flag at a time: the screen is a page of
    switches saved together, and a per-kind endpoint would need the client to
    diff its own state and issue N requests that can half-fail.

    Anything not in ``SILENCEABLE`` is refused rather than dropped quietly --
    a request to silence an unprotected-position alert should be told no, not
    accepted and ignored.
    """

    muted: tuple[str, ...] = ()


class OwnerDefaultsOut(ApiResponse):
    """What a newly-added channel inherits, and what an override falls back to.

    **This is the tail of every resolution chain and it had no screen.** The
    columns have existed since the schema was written -- ``routing row ->
    channel -> these defaults`` -- but nothing in the Mini App could read or
    write them, so "which account does a channel I just added actually trade
    on?" was a question only the database could answer.

    ``default_channel_mode`` is an *account selector*, not a behaviour flag:
    monitoring routes to the demo account, trading to the live one, and the
    executor does the same thing either way.
    """

    default_channel_mode: ChannelMode
    #: Which account each mode routes to. Named, never discovered by scanning
    #: for "an account whose environment is testnet" -- with two demo accounts a
    #: scan picks one by an ordering nobody chose.
    monitoring_account_id: int | None = None
    trading_account_id: int | None = None
    default_risk_profile_id: int | None = None
    default_size_multiplier: Amount
    #: The parallel-position switch. This field was once missing here and it
    #: made the switch lie: the PATCH persisted, the next GET came back without
    #: the field, and the client's chip snapped back to off while the server
    #: quietly traded under the new setting.
    allow_parallel_same_symbol: bool = False


class OwnerDefaultsUpdate(ApiRequest):
    """A partial edit of the defaults. ``exclude_unset`` decides what applies.

    The account ids are nullable *and* optional, and the two differ: absent
    leaves the account alone, ``null`` unsets it -- which is a real instruction,
    because an owner may want a mode to resolve to nothing until they have
    chosen an account for it.
    """

    default_channel_mode: ChannelMode | None = None
    monitoring_account_id: int | None = None
    trading_account_id: int | None = None
    default_risk_profile_id: int | None = None
    default_size_multiplier: Annotated[Amount, Field(gt=0)] | None = None
    allow_parallel_same_symbol: bool | None = None


class TrailingRuleIn(ApiRequest):
    """When target ``index`` fills, move the stop to the entry or to an earlier target.

    The shape :func:`src.domain.brackets.evaluate_trailing` reads. Validated
    here because a rule the interpreter cannot use is reported and skipped at
    the moment a real target fills -- which is the wrong time to find out.
    """

    on: Literal["tp"] = "tp"
    index: Annotated[int, Field(ge=1, le=5)]
    action: Literal["sl_to_entry", "sl_to_tp"]
    #: For ``sl_to_tp``: which target the stop moves to. Always an earlier one.
    tp_index: Annotated[int, Field(ge=1, le=4)] | None = None
    #: Beyond the level, in the profitable direction -- "entry plus a little"
    #: is how a break-even stop covers its fees.
    offset_pct: Annotated[Amount, Field(ge=0, le=5)] = Decimal(0)

    @model_validator(mode="after")
    def _earlier_target(self) -> TrailingRuleIn:
        if self.action == "sl_to_tp":
            if self.tp_index is None:
                raise ValueError("moving the stop to a target needs that target's number")
            if self.tp_index >= self.index:
                raise ValueError(
                    f"on target {self.index} the stop can move to an earlier target, "
                    f"not to target {self.tp_index}"
                )
        elif self.tp_index is not None:
            raise ValueError("a move to the entry names no target")
        return self

    def as_rule(self) -> dict[str, object]:
        rule: dict[str, object] = {
            "on": self.on,
            "index": self.index,
            "action": self.action,
            "offset_pct": str(self.offset_pct),
        }
        if self.tp_index is not None:
            rule["tp_index"] = self.tp_index
        return rule


class RiskProfileUpdate(ApiRequest):
    """A partial edit of one profile.

    **Every field is optional and ``exclude_unset`` decides what is applied**,
    the same rule :class:`ChannelUpdate` follows: a profile has forty-odd fields
    and a client that had to send all of them to change one would overwrite
    whatever it read a minute ago with whatever somebody else has since changed.

    **Only the rules the Mini App can actually reach are here.** The trailing
    ladder, the symbol allow-list and the trade window are edited elsewhere or
    not at all yet; adding them to this schema before there is a screen for them
    would mean an endpoint whose contract promises more than anything sends.

    Bounds are declared rather than checked in the handler, so a refusal is a
    422 that names the field instead of a 500 that names a constraint.
    """

    name: str | None = None

    risk_mode: RiskMode | None = None
    risk_value: Annotated[Amount, Field(gt=0)] | None = None
    max_risk_pct: Annotated[Amount, Field(gt=0, le=100)] | None = None
    #: Share of free margin one position may consume. It was a seeded 50% with
    #: no row on the gates screen or field in this schema, so an owner who set
    #: "risk 100%" still saw "allowed 15.33" on a 30.66 balance.
    max_margin_utilization_pct: Annotated[Amount, Field(gt=0, le=100)] | None = None
    on_insufficient_margin: OnInsufficientMargin | None = None

    leverage_mode: LeverageMode | None = None
    leverage: Annotated[int, Field(ge=1, le=500)] | None = None
    #: 500 is a retail broker ceiling; crypto perps are far below it, but the
    #: column is shared and the screen narrows the range by venue.
    max_leverage: Annotated[int, Field(ge=1, le=500)] | None = None
    margin_mode: MarginMode | None = None

    use_signal_sl: bool | None = None
    use_signal_tp: bool | None = None
    #: Off means a signal whose every target is behind the price is refused;
    #: on means it opens stop-only. Part of the profile so the owner can choose.
    enter_without_target: bool | None = None
    #: Fallback distances when the signal carries none. Crypto uses the
    #: percentage; a broker uses pips and the symbol's own pip size.
    default_sl_pct: Annotated[Amount, Field(gt=0, le=100)] | None = None
    default_tp_pct: Annotated[Amount, Field(gt=0, le=100)] | None = None
    default_sl_pips: Annotated[Amount, Field(gt=0, le=10_000)] | None = None
    default_tp_pips: Annotated[Amount, Field(gt=0, le=100_000)] | None = None
    entry_mode: EntryMode | None = None
    #: Bounded by the ``max_entries_range`` CHECK, not by a number chosen here.
    #:
    #: **``entry_mode`` was settable without this and that made "ladder" a
    #: lie.** The planner truncates a signal's entries to ``max_entries``, so an
    #: owner switching to ladder on a profile seeded at one entry placed exactly
    #: the single order ``first_only`` would have placed -- and nothing on the
    #: screen said so. The two travel together now.
    #:
    #: Changing it also rewrites ``entry_allocation``, whose length the database
    #: requires to match; see :func:`~src.domain.profile_edit.companion_changes`.
    max_entries: Annotated[int, Field(ge=1, le=10)] | None = None
    order_type: EntryOrderType | None = None

    #: How the filled position is split across the signal's targets, and -- by
    #: its length -- how many targets the owner trades at all.
    #:
    #: **The count is not sent, it is derived.** ``tp_count`` and ``tp_shares``
    #: are two columns with a CHECK tying them together
    #: (``array_length(tp_shares, 1) = tp_count``), and a client free to send
    #: both is a client free to send them disagreeing. The array is what the
    #: screen edits, so the array is the one field, and
    #: :func:`~src.domain.profile_edit.companion_changes` sets the count from
    #: its length.
    #:
    #: Five is the database's ceiling (``tp_count BETWEEN 1 AND 5``), and the
    #: Mini App offered six until this was wired -- a rung that would have been
    #: refused by a constraint at save time rather than by the control that
    #: added it.
    tp_shares: Annotated[list[Amount], Field(min_length=1, max_length=5)] | None = None

    daily_sl_limit: Annotated[int, Field(ge=0, le=100)] | None = None
    #: Nullable *and* optional, and the two mean different things: absent leaves
    #: the limit alone, ``null`` removes it. ``exclude_unset`` is what keeps
    #: those apart, which is why this cannot be filtered by ``exclude_none``.
    daily_loss_usd_limit: Annotated[Amount, Field(gt=0)] | None = None
    daily_profit_target_usd: Annotated[Amount, Field(gt=0)] | None = None
    max_open_positions: Annotated[int, Field(ge=1, le=200)] | None = None
    max_open_positions_per_symbol: Annotated[int, Field(ge=1, le=50)] | None = None
    max_total_notional_usd: Annotated[Amount, Field(gt=0)] | None = None
    max_position_notional_usd: Annotated[Amount, Field(gt=0)] | None = None
    cooldown_seconds_per_symbol: Annotated[int, Field(ge=0, le=86_400)] | None = None

    on_unprotected: OnUnprotected | None = None
    side_filter: SideFilter | None = None
    on_edit: OnEdit | None = None
    signal_expiration_minutes: Annotated[int, Field(ge=1, le=10_080)] | None = None
    #: Moving the stop as targets fill. Off, or a list of rules -- one per
    #: target at most. The screen offers presets and a per-target table; both
    #: arrive here as rules.
    trailing_enabled: bool | None = None
    trailing_rules: Annotated[list[TrailingRuleIn], Field(max_length=5)] | None = None
    max_signal_age_seconds: Annotated[int, Field(ge=1, le=86_400)] | None = None

    @field_validator("trailing_rules")
    @classmethod
    def _one_rule_per_target(
        cls, rules: list[TrailingRuleIn] | None
    ) -> list[TrailingRuleIn] | None:
        if rules is None:
            return None
        seen = [rule.index for rule in rules]
        if len(seen) != len(set(seen)):
            raise ValueError("one rule per target")
        return sorted(rules, key=lambda rule: rule.index)

    @field_validator("tp_shares")
    @classmethod
    def _shares_close_the_position(cls, shares: list[Amount] | None) -> list[Amount] | None:
        """Every share positive, and the whole of it spent.

        ``sst_num_sum(tp_shares) = 100`` is a database CHECK, so this is not the
        only thing standing between a bad ladder and the table -- it is what
        makes the refusal legible. Reaching the constraint gives the owner a 500
        naming ``tp_shares_sum_100``; refusing here gives them a 422 saying the
        shares add up to 97.
        """
        if shares is None:
            return None
        if any(share <= 0 for share in shares):
            raise ValueError("every share must be greater than zero")
        if (spent := sum(shares)) != 100:
            raise ValueError(f"the shares must add up to 100%, these add up to {spent}")
        return shares


class RiskProfileOut(ApiResponse):
    """One profile, flat. The client does the grouping."""

    profile_id: int
    name: str
    is_default: bool

    risk_mode: RiskMode
    risk_value: Amount
    max_risk_pct: Amount
    on_insufficient_margin: OnInsufficientMargin
    max_margin_utilization_pct: Amount

    leverage_mode: LeverageMode
    leverage: int
    max_leverage: int
    margin_mode: MarginMode

    tp_count: int
    tp_shares: tuple[Amount, ...] = ()
    use_signal_sl: bool = True
    use_signal_tp: bool = True
    enter_without_target: bool = False
    default_sl_pct: Amount
    default_tp_pct: Amount
    default_sl_pips: Amount
    default_tp_pips: Amount
    default_tp_pcts: tuple[Amount, ...] = ()
    max_sl_distance_pct: Amount

    entry_mode: EntryMode
    max_entries: int
    entry_allocation: tuple[Amount, ...] = ()
    order_type: EntryOrderType
    slippage_bps: int

    trailing_enabled: bool = False
    trailing_rules: tuple[dict, ...] = ()

    daily_sl_limit: int
    daily_loss_usd_limit: Amount | None = None
    daily_profit_target_usd: Amount | None = None
    max_open_positions: int
    max_open_positions_per_symbol: int
    max_total_notional_usd: Amount | None = None
    max_position_notional_usd: Amount | None = None
    min_notional_usd: Amount | None = None
    cooldown_seconds_per_symbol: int

    #: These five were settable on the model and absent here -- rules an owner
    #: could be refused by and could not read. The coverage test now derives
    #: itself from the model's columns, so the next one cannot go quiet.
    on_unprotected: OnUnprotected
    side_filter: SideFilter
    on_edit: OnEdit
    signal_expiration_minutes: int
    max_signal_age_seconds: int

    trade_window_from: int
    trade_window_to: int
    trade_days: tuple[int, ...] = ()
    timezone: str
    allow_symbols: tuple[str, ...] = ()
    block_symbols: tuple[str, ...] = ()


__all__ = [
    "ChannelCreate",
    "ChannelOut",
    "ChannelUpdate",
    "DialogOut",
    "NotificationPrefs",
    "NotificationPrefsUpdate",
    "RiskProfileOut",
    "RiskProfileUpdate",
    "RouteOut",
    "RouteUpsert",
]
