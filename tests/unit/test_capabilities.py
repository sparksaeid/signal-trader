"""Capability resolution.

Two of these tests read the *installed* ccxt rather than a fixture, on purpose.
ADR-004 was originally decided from a summary of ccxt's git master and turned out
to disagree with the released version on four flags. Pinning the venue answers to
the library actually in `.venv` means a `uv lock --upgrade` that changes them
fails the build instead of quietly changing how the bot trades.
"""

from __future__ import annotations

import ccxt
import ccxt.pro
import pytest

from src.exchanges.capabilities import PAPER, Capabilities, from_ccxt
from src.exchanges.errors import NotSupportedError

pytestmark = pytest.mark.unit


def test_a_venue_with_no_stop_of_any_kind_is_refused() -> None:
    """The gate that ADR-004 exists to enforce."""
    blind = Capabilities()
    assert not blind.can_hold_stop

    with pytest.raises(NotSupportedError) as exc:
        blind.require_stop("nowhere")
    assert "nowhere" in str(exc.value)


@pytest.mark.parametrize("kind", ["stop_on_entry", "stop_order", "trigger_order"])
def test_any_one_form_of_stop_is_enough_to_be_tradable(kind: str) -> None:
    caps = Capabilities(**{kind: True})
    assert caps.can_hold_stop
    caps.require_stop("somewhere")  # does not raise


def test_only_an_attached_stop_closes_the_naked_window() -> None:
    """A separate stop order is a stop; it is not a *zero* naked window.

    The distinction drives whether the protection watchdog starts a clock, so
    conflating the two would make an unprotected position look protected.
    """
    assert Capabilities(stop_on_entry=True).zero_naked_window
    assert not Capabilities(stop_order=True, trigger_order=True).zero_naked_window


def test_positions_can_be_followed_without_a_position_stream() -> None:
    """Orders plus fills are enough to synthesise position state."""
    assert Capabilities(watch_positions=True).can_stream_positions
    assert Capabilities(watch_orders=True, watch_my_trades=True).can_stream_positions
    assert not Capabilities(watch_orders=True).can_stream_positions


def test_an_override_upgrades_a_venue_without_a_code_change() -> None:
    caps = Capabilities(stop_order=True)
    upgraded = caps.with_overrides({"stop_on_entry": True})

    assert upgraded.stop_on_entry
    assert upgraded.stop_order, "an override must not reset the fields it does not name"
    assert not caps.stop_on_entry, "the original is frozen and must be unchanged"


def test_a_misspelled_override_is_an_error_not_a_no_op() -> None:
    """It arrives from a JSONB column, where a typo is invisible."""
    with pytest.raises(ValueError, match="native_stop_order"):
        Capabilities().with_overrides({"native_stop_order": True})


def test_ccxt_emulation_does_not_count_as_support() -> None:
    """ccxt reports client-side emulation as the string 'emulated'.

    An emulated stop lives in our process, which is the arrangement the client
    declined -- so it must read as no stop at all.
    """
    caps = from_ccxt({"has": {"createStopOrder": "emulated", "createTriggerOrder": None}})
    assert not caps.stop_order
    assert not caps.can_hold_stop


def test_bingx_can_do_everything_this_project_needs() -> None:
    caps = from_ccxt(ccxt.bingx().describe(), ccxt.pro.bingx().describe())

    assert caps.stop_on_entry, "the stop must be attachable to the entry order"
    assert caps.trigger_order, "the take-profit ladder needs trigger orders"
    assert caps.batch_orders and caps.set_leverage and caps.set_position_mode
    assert caps.fetch_positions
    assert caps.can_stream_positions
    assert caps.demo_environment, "phase 2 is built against BingX demo (VST)"

    # It will say which position mode the account is in, which matters: this
    # system runs one-way and a hedge-mode account rejects every order.
    assert caps.fetch_position_mode

    # The one thing it cannot do, recorded so the recovery path stays honest:
    # after an ambiguous timeout the order has to be found by sweeping.
    assert not caps.fetch_order_by_client_id


def test_toobit_still_cannot_hold_a_stop_through_ccxt() -> None:
    """ADR-004's finding, asserted rather than remembered.

    The venue's own API does support stops; the installed ccxt cannot reach
    them. If a ccxt upgrade changes this, that is a decision to revisit -- so it
    should arrive as a failing test, not as a surprise in production.
    """
    caps = from_ccxt(ccxt.toobit().describe())

    assert not caps.can_hold_stop
    assert not caps.demo_environment


def test_paper_can_do_everything_a_real_venue_can() -> None:
    """Otherwise a paper run would not exercise the live code path."""
    assert PAPER.can_hold_stop
    assert PAPER.zero_naked_window
    assert all(PAPER.to_dict().values())
