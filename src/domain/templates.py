"""Starter postures for the risk gates -- a place to begin, not a cage.

**These used to be two rows in the database and that was the wrong shape.** The
seed created «محافظه‌کارانه» and «تهاجمی» as two profiles, and the Mini App edits
exactly one of them -- ``profiles.find(is_default)``. So the aggressive row was
an orphan: it existed, it could never be seen or chosen, and it made the profile
list look like a two-way switch that was in fact a single set of rules. Worse,
the *name* stopped describing the rules the moment a gate was edited, leaving a
profile called "conservative" running at 5% risk.

So there is now one profile -- the owner's rules, unnamed on screen because a
name that cannot stay true is worse than no name -- and these two are
**templates**: a button that fills the form, which the owner then edits freely
and saves, or does not. Nothing here is ever written by itself.

**A template only sets gates the Mini App can actually edit**, and the test
``tests/unit/test_templates.py`` holds it to that. Applying a template that
quietly changed the trailing ladder or the symbol allow-list, both of which have
no screen, would make the app responsible for settings it cannot show -- the
owner would see nine rows move and a tenth rule change behind them.

So the set below is exactly the gates sheet's own rows (``miniapp
features/settings/gates.ts``) minus its two USD limits, and those two are left
alone deliberately: a daily loss limit and a notional cap are meaningful only
against an account size, and a template that guessed at them would hand a small
account a cap it can never reach or a large one a limit that stops it on the
first trade.

This module is the single source. :mod:`scripts.seed` builds the first profile
from :data:`CONSERVATIVE`, and ``GET /meta/risk-templates`` serves both to the
client, so the numbers exist once.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from src.domain.enums import (
    EntryMode,
    Language,
    LeverageMode,
    OnInsufficientMargin,
    OnUnprotected,
    RiskMode,
    SideFilter,
    VenueKind,
)


@dataclass(frozen=True)
class RiskTemplate:
    """One starter posture, with the words for it in both languages."""

    #: Stable identifier. The client keys off this, never off the name.
    code: str
    fa: str
    en: str
    #: One line saying who it is for, shown under the name.
    fa_note: str
    en_note: str
    #: Which account family the posture is sized for. The gates sheet offers
    #: only the templates for the venue of the account it routes to, because a
    #: three-step crypto ladder and a 0.01-lot forex entry are not the same
    #: shape and the numbers do not transfer.
    venue: VenueKind = VenueKind.CRYPTO_PERP
    #: The gates it sets, by their profile field name. Every key here must be a
    #: field ``RiskProfileUpdate`` accepts, or applying it would 422.
    gates: dict[str, Any] = field(default_factory=dict)

    def words(self, language: Language) -> tuple[str, str]:
        return (self.fa, self.fa_note) if language is Language.FA else (self.en, self.en_note)


CONSERVATIVE = RiskTemplate(
    code="conservative",
    fa="محافظه‌کارانه",
    en="Conservative",
    fa_note="ریسک کم، اهرم پایین، یک ورود در هر سیگنال.",
    en_note="Small risk, low leverage, one entry per signal.",
    gates={
        "risk_mode": RiskMode.PERCENT_BALANCE,
        "risk_value": Decimal("0.5"),
        # Keep the hard implied-risk guard explicit when the template is
        # applied.  It is a visible gate now, so leaving the previous profile's
        # value behind would make the supposedly conservative posture depend
        # on whatever the owner happened to configure before it.
        "max_risk_pct": Decimal("3"),
        "max_leverage": 10,
        # Said out loud now that the gates sheet shows it: the leverage a
        # signal that names none is opened at. The seed used to write a 3 no
        # screen displayed, and a signal without a leverage traded at 3x while
        # the owner was looking at this 10.
        "leverage": 5,
        "leverage_mode": LeverageMode.FROM_SIGNAL_CAPPED,
        "max_open_positions": 3,
        # One position per symbol: the conservative posture also refuses a
        # similar signal while the first still holds its slot, which is the
        # default reading of «پذیرش سیگنال مشابه» being off.
        "max_open_positions_per_symbol": 1,
        "daily_sl_limit": 2,
        "entry_mode": EntryMode.FIRST_ONLY,
        "max_entries": 1,
        "signal_expiration_minutes": 60,
        # Shrink rather than refuse: a trade sized down to what the margin
        # allows is the conservative answer, not skipping the signal.
        "max_margin_utilization_pct": Decimal("50"),
        "on_insufficient_margin": OnInsufficientMargin.SHRINK,
        # A position whose stop never landed is the one thing this posture will
        # not hold.
        "on_unprotected": OnUnprotected.CLOSE,
        "side_filter": SideFilter.BOTH,
        # A signal with nothing left to aim at is not a trade here.
        "enter_without_target": False,
        # Fallbacks for a signal with no stop/target. The venue decides which
        # pair is used: percent on a crypto venue, pips on a broker.
        "default_sl_pct": Decimal("2"),
        "default_tp_pct": Decimal("3"),
        "default_sl_pips": Decimal("20"),
        "default_tp_pips": Decimal("40"),
    },
)

AGGRESSIVE = RiskTemplate(
    code="aggressive",
    fa="تهاجمی",
    en="Aggressive",
    fa_note="ریسک بیشتر، اهرم بالاتر، ورود پلکانی در سه قیمت.",
    en_note="More risk, higher leverage, a three-step ladder into each signal.",
    gates={
        "risk_mode": RiskMode.PERCENT_BALANCE,
        "risk_value": Decimal("2"),
        "max_risk_pct": Decimal("3"),
        "max_leverage": 25,
        "leverage": 10,
        "leverage_mode": LeverageMode.FROM_SIGNAL_CAPPED,
        "max_open_positions": 8,
        # Two per symbol: the aggressive posture pairs the ladder's rungs and a
        # re-posted idea with room to hold them. The per-symbol cap is what the
        # parallel-position switch leans on, so a template that turned it up
        # without raising this would apply a posture that refuses what it seems
        # to allow.
        "max_open_positions_per_symbol": 2,
        "daily_sl_limit": 4,
        # Ladder and max_entries travel together or the ladder is a lie: the
        # planner truncates the signal's entries to `max_entries`, so "ladder"
        # with one entry allowed places exactly the single order `first_only`
        # would have placed.
        "entry_mode": EntryMode.LADDER,
        "max_entries": 3,
        "signal_expiration_minutes": 60,
        "max_margin_utilization_pct": Decimal("50"),
        "on_insufficient_margin": OnInsufficientMargin.SHRINK,
        "on_unprotected": OnUnprotected.CLOSE,
        "side_filter": SideFilter.BOTH,
        "enter_without_target": False,
        # Fallbacks for a signal with no stop/target. The venue decides which
        # pair is used: percent on a crypto venue, pips on a broker.
        "default_sl_pct": Decimal("2"),
        "default_tp_pct": Decimal("3"),
        "default_sl_pips": Decimal("20"),
        "default_tp_pips": Decimal("40"),
    },
)

FOREX_CONSERVATIVE = RiskTemplate(
    code="forex_conservative",
    fa="فارکس محافظه‌کارانه",
    en="Forex conservative",
    fa_note="ریسک کم، اهرم بروکر، یک ورود و یک حد سود در هر سیگنال.",
    en_note="Small risk, broker-sized leverage, one entry and one target per signal.",
    venue=VenueKind.MT5,
    gates={
        "risk_mode": RiskMode.PERCENT_BALANCE,
        "risk_value": Decimal("0.5"),
        "max_risk_pct": Decimal("3"),
        # A retail terminal routinely offers 1:100 and 1:300; the crypto
        # ceiling of 125 is not the broker's ceiling and must not be inherited
        # as if it were.
        "max_leverage": 100,
        "leverage": 10,
        "leverage_mode": LeverageMode.FROM_SIGNAL_CAPPED,
        "max_open_positions": 3,
        "max_open_positions_per_symbol": 1,
        "daily_sl_limit": 2,
        "entry_mode": EntryMode.FIRST_ONLY,
        "max_entries": 1,
        # A forex signal can stay valid through a session; an hour is a crypto
        # convention that would cancel most of them before the London open.
        "signal_expiration_minutes": 240,
        "max_margin_utilization_pct": Decimal("50"),
        "on_insufficient_margin": OnInsufficientMargin.SHRINK,
        "on_unprotected": OnUnprotected.CLOSE,
        "side_filter": SideFilter.BOTH,
        "enter_without_target": False,
        # Fallbacks for a signal with no stop/target. The venue decides which
        # pair is used: percent on a crypto venue, pips on a broker.
        "default_sl_pct": Decimal("2"),
        "default_tp_pct": Decimal("3"),
        "default_sl_pips": Decimal("20"),
        "default_tp_pips": Decimal("40"),
    },
)

FOREX_ACTIVE = RiskTemplate(
    code="forex_active",
    fa="فارکس فعال",
    en="Forex active",
    fa_note="ریسک بیشتر، اهرم بالاتر، اما همچنان یک ورود و یک حد سود.",
    en_note="More risk and broker leverage, still one entry and one target.",
    venue=VenueKind.MT5,
    gates={
        "risk_mode": RiskMode.PERCENT_BALANCE,
        "risk_value": Decimal("1.5"),
        "max_risk_pct": Decimal("4"),
        "max_leverage": 200,
        "leverage": 20,
        "leverage_mode": LeverageMode.FROM_SIGNAL_CAPPED,
        "max_open_positions": 5,
        # One position per symbol on purpose: a broker account can hold two
        # tickets in the same symbol, and doubling a losing forex position is
        # the expensive way to discover that.
        "max_open_positions_per_symbol": 1,
        "daily_sl_limit": 4,
        "entry_mode": EntryMode.FIRST_ONLY,
        "max_entries": 1,
        "signal_expiration_minutes": 240,
        "max_margin_utilization_pct": Decimal("50"),
        "on_insufficient_margin": OnInsufficientMargin.SHRINK,
        "on_unprotected": OnUnprotected.CLOSE,
        "side_filter": SideFilter.BOTH,
        "enter_without_target": False,
        # Fallbacks for a signal with no stop/target. The venue decides which
        # pair is used: percent on a crypto venue, pips on a broker.
        "default_sl_pct": Decimal("2"),
        "default_tp_pct": Decimal("3"),
        "default_sl_pips": Decimal("20"),
        "default_tp_pips": Decimal("40"),
    },
)

#: Order matters -- it is the order they are offered in, and the safer one is
#: first because it is the one an owner should have to think about *leaving*.
TEMPLATES: tuple[RiskTemplate, ...] = (
    CONSERVATIVE,
    AGGRESSIVE,
    FOREX_CONSERVATIVE,
    FOREX_ACTIVE,
)

BY_CODE: dict[str, RiskTemplate] = {template.code: template for template in TEMPLATES}


def seed_profile(template: RiskTemplate = CONSERVATIVE) -> dict[str, Any]:
    """The first profile a fresh database gets.

    The template's gates plus the few columns a profile needs that no template
    sets: it is the owner's single set of rules, so it is the default, and its
    name is stored only because the column is ``NOT NULL`` -- nothing renders it.
    """
    from src.db.models.risk_profile import DEFAULT_TRAILING_RULES

    return {
        "name": template.fa,
        "is_default": True,
        "trailing_rules": DEFAULT_TRAILING_RULES,
        **template.gates,
        # From the template when it names one, else a quarter of its ceiling
        # bounded below by 1 and above by 5. It used to be min(3, ceiling) --
        # a number no screen displayed, which is how the client's signals
        # without a leverage opened at 3x while the panel showed a ceiling of
        # 10 and the owner reasonably concluded 3 came from nowhere.
        "leverage": int(
            template.gates.get("leverage", min(5, int(template.gates["max_leverage"])))
        ),
        "entry_allocation": _allocation(int(template.gates["max_entries"])),
    }


def _allocation(count: int) -> list[Decimal]:
    from src.domain.profile_edit import entry_split

    return entry_split(count)


__all__ = [
    "AGGRESSIVE",
    "BY_CODE",
    "CONSERVATIVE",
    "FOREX_ACTIVE",
    "FOREX_CONSERVATIVE",
    "TEMPLATES",
    "RiskTemplate",
    "seed_profile",
]
