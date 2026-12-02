"""What the pool writes onto an account row, and why it has to.

Three columns on `exchange_account` were read by the gates, displayed by the
Mini App, and written by nothing: `breaker_state`, `consecutive_failures`, and
the health of an account whose adapter never started. Each one made the settings
screen say a comfortable thing about an account that could not trade.

Plain values and no database: what is under test is a rule about which fact
wins, and a rule that needs Postgres to state is a rule in the wrong place.
"""

from __future__ import annotations

import pytest

from src.db.models.account import ExchangeAccount
from src.domain.enums import BreakerState, Environment, ExchangeCode, HealthStatus, PositionMode
from src.runtime.adapters import AdapterPool

pytestmark = pytest.mark.unit


def account(**overrides) -> ExchangeAccount:
    """A row as the database hands one back.

    The column defaults are applied by PostgreSQL on insert, so a freshly
    constructed ORM object has `None` where a loaded one has `closed` and `0`.
    Stated here rather than left to surprise: what these tests are about is the
    transition, not SQLAlchemy's default timing.
    """
    row = ExchangeAccount(
        owner_id=1,
        label="probe",
        exchange_code=ExchangeCode.BINGX,
        environment=Environment.TESTNET,
        is_enabled=True,
        priority=1,
    )
    row.breaker_state = BreakerState.CLOSED
    row.consecutive_failures = 0
    row.position_mode = PositionMode.ONEWAY
    row.health_status = HealthStatus.UNKNOWN
    for key, value in overrides.items():
        setattr(row, key, value)
    return row


class _Breaker:
    def __init__(self, state: BreakerState, failures: int) -> None:
        self.state = state
        self.failures = failures


class _Adapter:
    """Only the attributes the pool reaches for."""

    def __init__(self, breaker: _Breaker | None = None, on_venue: PositionMode | None = None):
        if breaker is not None:
            self.resilience = type("R", (), {"breaker": breaker})()
        self.position_mode_on_venue = on_venue
        self.declared_position_mode = PositionMode.ONEWAY


class TestTheBreakerIsPublished:
    """The real breaker is `Resilience`'s, in memory, and it works. These
    columns are how the gates and the screen get to see it -- and they were
    `closed` and `0` from the day the row was inserted, for ever."""

    def test_a_tripped_breaker_reaches_the_row(self) -> None:
        row = account()
        assert row.breaker_state is BreakerState.CLOSED

        AdapterPool._mirror_breaker(row, _Adapter(_Breaker(BreakerState.OPEN, 4)))  # type: ignore[arg-type]

        assert row.breaker_state is BreakerState.OPEN
        assert row.consecutive_failures == 4

    def test_and_that_is_what_fences_the_account_off(self) -> None:
        """`is_tradable` has required a closed breaker all along, against a
        value nothing could open. Repeated venue rejections could never stop an
        account trading."""
        row = account(health_status=HealthStatus.HEALTHY)
        assert row.is_tradable

        AdapterPool._mirror_breaker(row, _Adapter(_Breaker(BreakerState.OPEN, 5)))  # type: ignore[arg-type]

        assert not row.is_tradable

    def test_recovery_is_published_too(self) -> None:
        row = account(breaker_state=BreakerState.OPEN, consecutive_failures=5)

        AdapterPool._mirror_breaker(row, _Adapter(_Breaker(BreakerState.CLOSED, 0)))  # type: ignore[arg-type]

        assert row.breaker_state is BreakerState.CLOSED
        assert row.consecutive_failures == 0

    def test_an_adapter_without_one_is_left_alone(self) -> None:
        """The paper simulator has no breaker, and inventing a state for it
        would fence off the one account that cannot fail."""
        row = account()

        AdapterPool._mirror_breaker(row, _Adapter())  # type: ignore[arg-type]

        assert row.breaker_state is BreakerState.CLOSED


class TestThePositionModeCorrection:
    def test_the_row_follows_the_venue_once(self) -> None:
        row = account(position_mode=PositionMode.ONEWAY)
        adapter = _Adapter(on_venue=PositionMode.HEDGE)

        AdapterPool._correct_position_mode(row, adapter)  # type: ignore[arg-type]

        assert row.position_mode is PositionMode.HEDGE
        # And stops reporting a disagreement that is now settled.
        assert adapter.position_mode_on_venue is None

    def test_an_agreeing_row_is_untouched(self) -> None:
        row = account(position_mode=PositionMode.HEDGE)

        AdapterPool._correct_position_mode(row, _Adapter(on_venue=PositionMode.HEDGE))  # type: ignore[arg-type]

        assert row.position_mode is PositionMode.HEDGE
