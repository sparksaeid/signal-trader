"""The resolution chain: routing row -> channel -> owner defaults.

Every test here is a plain value passed to a pure function. That is the point of
splitting the resolver from the repository: the rules that decide which account
real money lands on are testable without a database, a session, or a fixture.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import pytest

from src.domain.enums import ChannelMode
from src.trading.routing import (
    ResolvedRoute,
    RouteDenial,
    resolve_account,
    resolve_mode,
    resolve_route,
)

DEMO = 10
LIVE = 20
OTHER_DEMO = 11
OTHER_LIVE = 21


@dataclass
class FakeChannel:
    id: int = 1
    mode: ChannelMode | None = None
    monitoring_account_id: int | None = None
    trading_account_id: int | None = None
    risk_profile_id: int | None = None
    allow_parallel_same_symbol: bool | None = None


@dataclass
class FakeDefaults:
    default_channel_mode: ChannelMode = ChannelMode.MONITORING
    monitoring_account_id: int | None = DEMO
    trading_account_id: int | None = LIVE
    default_risk_profile_id: int | None = 100
    default_size_multiplier: Decimal = Decimal(1)
    allow_parallel_same_symbol: bool = False


@dataclass
class FakeOverride:
    exchange_account_id: int = DEMO
    is_enabled: bool = True
    risk_profile_id: int | None = None
    size_multiplier: Decimal = Decimal(1)
    invert_side: bool = False


def route(channel=None, defaults=None, override=None, live_armed=True, live_account_ids=(LIVE,)):
    """Resolve a route.

    ``live_armed`` defaults to True *here* and to False in `resolve_route`
    itself, and the difference is deliberate: production must fail closed, while
    a test about mode or account resolution should not have to say "and the
    owner had armed live trading" to ask its actual question. The arm has its
    own tests below.
    """
    return resolve_route(
        channel=channel or FakeChannel(),
        defaults=defaults or FakeDefaults(),
        override=override,
        live_armed=live_armed,
        live_account_ids=live_account_ids,
    )


class TestInheritance:
    def test_an_untouched_channel_resolves_entirely_from_defaults(self) -> None:
        found = route()
        assert isinstance(found, ResolvedRoute)
        assert found.mode is ChannelMode.MONITORING
        assert found.exchange_account_id == DEMO
        assert found.risk_profile_id == 100
        assert found.size_multiplier == Decimal(1)

    def test_changing_a_default_moves_every_channel_that_has_not_opted_out(self) -> None:
        """The behaviour the word "default" promises.

        The reference copied its defaults onto each channel at insert time, so
        changing one afterwards moved nothing at all.
        """
        channel = FakeChannel()
        before = route(channel)
        after = route(channel, FakeDefaults(monitoring_account_id=OTHER_DEMO))
        assert isinstance(before, ResolvedRoute) and isinstance(after, ResolvedRoute)
        assert before.exchange_account_id == DEMO
        assert after.exchange_account_id == OTHER_DEMO

    def test_an_override_survives_a_default_change(self) -> None:
        channel = FakeChannel(monitoring_account_id=OTHER_DEMO)
        found = route(channel, FakeDefaults(monitoring_account_id=DEMO))
        assert isinstance(found, ResolvedRoute)
        assert found.exchange_account_id == OTHER_DEMO


class TestMode:
    def test_mode_selects_the_account(self) -> None:
        """Mode is an account selector, not a behaviour flag."""
        monitoring = route(FakeChannel(mode=ChannelMode.MONITORING))
        trading = route(FakeChannel(mode=ChannelMode.TRADING))
        assert isinstance(monitoring, ResolvedRoute) and isinstance(trading, ResolvedRoute)
        assert monitoring.exchange_account_id == DEMO
        assert trading.exchange_account_id == LIVE
        assert not monitoring.is_live
        assert trading.is_live

    def test_a_new_channel_inherits_the_owners_starting_mode(self) -> None:
        defaults = FakeDefaults(default_channel_mode=ChannelMode.TRADING)
        found = route(FakeChannel(), defaults)
        assert isinstance(found, ResolvedRoute)
        assert found.mode is ChannelMode.TRADING

    def test_switching_mode_uses_that_modes_own_override(self) -> None:
        """Two override columns, not one.

        A channel moved to a different live account must keep sending its demo
        trades where they were going, and switching modes must not silently
        change which account was meant.
        """
        channel = FakeChannel(monitoring_account_id=OTHER_DEMO, trading_account_id=OTHER_LIVE)
        monitoring = route(FakeChannel(**{**vars(channel), "mode": ChannelMode.MONITORING}))
        trading = route(FakeChannel(**{**vars(channel), "mode": ChannelMode.TRADING}))
        assert isinstance(monitoring, ResolvedRoute) and isinstance(trading, ResolvedRoute)
        assert monitoring.exchange_account_id == OTHER_DEMO
        assert trading.exchange_account_id == OTHER_LIVE

    @pytest.mark.parametrize("mode", list(ChannelMode))
    def test_helpers_agree_with_the_full_resolve(self, mode: ChannelMode) -> None:
        channel, defaults = FakeChannel(mode=mode), FakeDefaults()
        found = resolve_route(channel=channel, defaults=defaults, live_armed=True)
        assert isinstance(found, ResolvedRoute)
        assert resolve_mode(channel, defaults) is found.mode
        assert resolve_account(channel, defaults, mode) == found.exchange_account_id


class TestFailClosed:
    def test_no_account_for_the_mode_is_denied(self) -> None:
        found = route(FakeChannel(), FakeDefaults(monitoring_account_id=None))
        assert isinstance(found, RouteDenial)
        assert found.code == "no_account_for_mode"

    def test_a_missing_demo_account_never_falls_through_to_the_live_one(self) -> None:
        """The accident this whole design exists to prevent.

        A monitoring channel with no demo account configured must be denied, not
        quietly promoted onto the account with real money in it.
        """
        found = route(
            FakeChannel(mode=ChannelMode.MONITORING),
            FakeDefaults(monitoring_account_id=None, trading_account_id=LIVE),
        )
        assert isinstance(found, RouteDenial)
        assert "monitoring" in found.detail

    def test_a_disabled_routing_row_is_denied(self) -> None:
        found = route(override=FakeOverride(is_enabled=False))
        assert isinstance(found, RouteDenial)
        assert found.code == "routing_disabled"


class TestOverrideRow:
    def test_the_routing_row_wins_on_every_field_it_sets(self) -> None:
        found = route(
            override=FakeOverride(
                risk_profile_id=999, size_multiplier=Decimal("0.5"), invert_side=True
            )
        )
        assert isinstance(found, ResolvedRoute)
        assert found.risk_profile_id == 999
        assert found.size_multiplier == Decimal("0.5")
        assert found.invert_side is True

    def test_multipliers_replace_rather_than_compound(self) -> None:
        """Two halves must not quietly become a quarter."""
        found = route(
            defaults=FakeDefaults(default_size_multiplier=Decimal("0.5")),
            override=FakeOverride(size_multiplier=Decimal("0.5")),
        )
        assert isinstance(found, ResolvedRoute)
        assert found.size_multiplier == Decimal("0.5")

    def test_risk_profile_walks_the_whole_chain(self) -> None:
        assert route().risk_profile_id == 100  # from defaults
        assert route(FakeChannel(risk_profile_id=200)).risk_profile_id == 200  # channel wins
        assert (
            route(
                FakeChannel(risk_profile_id=200), override=FakeOverride(risk_profile_id=300)
            ).risk_profile_id
            == 300
        )


class TestTotality:
    def test_nothing_optional_escapes_the_resolver(self) -> None:
        """The reason this boundary exists.

        Once NULL means inherit, ``settings.get("size_multiplier", 1)`` stops
        working -- ``dict.get`` defaults on a missing key, and a SQL NULL is a
        present key holding None. The reference reaches ``None / 100`` on the
        trade path that way. A total result makes the mistake unavailable.
        """
        found = route()
        assert isinstance(found, ResolvedRoute)
        assert isinstance(found.size_multiplier, Decimal)
        assert isinstance(found.invert_side, bool)
        assert isinstance(found.exchange_account_id, int)
        assert isinstance(found.mode, ChannelMode)

    def test_a_zero_id_does_not_fall_through_the_chain(self) -> None:
        """``or`` would be wrong here even though it reads the same.

        No id is 0 today, which is exactly why an ``or`` would survive review
        and fail later.
        """
        found = route(FakeChannel(risk_profile_id=0))
        assert isinstance(found, ResolvedRoute)
        assert found.risk_profile_id == 0


class TestTheArm:
    """Live trading takes two gates, and this is the owner's.

    The Mini App has had a press-and-hold control for it since phase 7 wired to
    `useState(false)` -- it lit up, it toasted, and the next signal traded
    exactly as it would have anyway. These say what the arm now actually does.
    """

    def test_a_trading_channel_routes_nowhere_while_disarmed(self) -> None:
        found = route(FakeChannel(mode=ChannelMode.TRADING), live_armed=False)
        assert isinstance(found, RouteDenial)
        assert found.code == "live_not_armed"

    def test_it_is_refused_rather_than_sent_to_the_demo_account(self) -> None:
        """The tempting answer, and the wrong one.

        Downgrading a live channel to demo puts fills on an account the owner is
        not watching, from a channel they pointed somewhere else -- and it would
        do it again on the next signal, quietly, for as long as the arm stayed
        off. Nothing happening is the legible outcome.
        """
        found = route(FakeChannel(mode=ChannelMode.TRADING), live_armed=False)
        assert not isinstance(found, ResolvedRoute), "a live channel must not fall back to demo"

    def test_monitoring_is_untouched_by_the_arm(self) -> None:
        """The arm is about real money. A demo channel has none at stake, and
        stopping it would make the arm a global pause -- which is the kill
        switch, and already exists."""
        found = route(FakeChannel(mode=ChannelMode.MONITORING), live_armed=False)
        assert isinstance(found, ResolvedRoute)
        assert found.exchange_account_id == DEMO

    def test_arming_lets_a_trading_channel_through(self) -> None:
        found = route(FakeChannel(mode=ChannelMode.TRADING), live_armed=True)
        assert isinstance(found, ResolvedRoute)
        assert found.exchange_account_id == LIVE

    def test_a_monitoring_channel_pointed_at_a_live_account_still_needs_the_arm(self) -> None:
        """The hole the mode test alone leaves open.

        The mode is a label for which of the owner's two account slots to read;
        it is not a fact about the account in that slot. Nothing stops the demo
        slot from holding a live account -- the accounts screen will put one
        there -- and until the resolver was told which accounts are real, that
        combination placed real orders with the arm switched off.

        The arm exists to gate real money, so this asks about the destination
        rather than about the word on the channel.
        """
        found = route(
            FakeChannel(mode=ChannelMode.MONITORING, monitoring_account_id=LIVE),
            live_armed=False,
        )
        assert isinstance(found, RouteDenial)
        assert found.code == "live_not_armed"

    def test_arming_lets_that_same_channel_through(self) -> None:
        found = route(
            FakeChannel(mode=ChannelMode.MONITORING, monitoring_account_id=LIVE),
            live_armed=True,
        )
        assert isinstance(found, ResolvedRoute)
        assert found.exchange_account_id == LIVE

    def test_a_demo_destination_is_never_gated(self) -> None:
        """The other half of the rule, and the half the owner asked for by name:
        channels on the demo account keep trading while the arm is off."""
        found = route(
            FakeChannel(mode=ChannelMode.MONITORING, monitoring_account_id=OTHER_DEMO),
            live_armed=False,
            live_account_ids=(LIVE, OTHER_LIVE),
        )
        assert isinstance(found, ResolvedRoute)
        assert found.exchange_account_id == OTHER_DEMO

    def test_an_unknown_account_is_not_assumed_to_be_a_demo_one(self) -> None:
        """Fail closed. An empty set means "nothing was found to be live",
        which on a failed lookup is indistinguishable from "everything is
        demo" -- so the mode test still has to stand on its own, and it does."""
        found = route(FakeChannel(mode=ChannelMode.TRADING), live_armed=False, live_account_ids=())
        assert isinstance(found, RouteDenial)
        assert found.code == "live_not_armed"

    def test_the_default_is_disarmed(self) -> None:
        """`resolve_route`'s own default, not the helper's. A signature that
        defaults to armed would make every future caller live by omission."""
        found = resolve_route(
            channel=FakeChannel(mode=ChannelMode.TRADING), defaults=FakeDefaults()
        )
        assert isinstance(found, RouteDenial)

    def test_every_denial_code_has_words_for_the_owner(self) -> None:
        """A code with no entry renders as the code itself on the signals
        screen, which is how `no_account_for_mode` would reach a Persian UI."""
        from src.trading.routing import DENIAL_LABELS

        for code in (
            "no_channel",
            "channel_disabled",
            "no_account_for_mode",
            "routing_disabled",
            "live_not_armed",
        ):
            assert code in DENIAL_LABELS, code
            fa, en = DENIAL_LABELS[code]
            assert fa and en and fa != en


def test_the_parallel_switch_inherits_down_the_chain() -> None:
    """Channel override first, then the owner default -- the same chain every
    other nullable channel column follows."""
    from src.trading.routing import resolve_parallel

    assert resolve_parallel(FakeChannel(), FakeDefaults()) is False
    assert resolve_parallel(FakeChannel(allow_parallel_same_symbol=False), FakeDefaults()) is False
    assert resolve_parallel(FakeChannel(allow_parallel_same_symbol=True), FakeDefaults()) is True
    assert (
        resolve_parallel(
            FakeChannel(allow_parallel_same_symbol=None),
            FakeDefaults(allow_parallel_same_symbol=True),
        )
        is True
    )
