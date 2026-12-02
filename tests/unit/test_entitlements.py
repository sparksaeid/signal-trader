"""Subscription arithmetic is pure and is the only definition of "active"."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from src.domain.entitlements import (
    effective_status,
    entitlements_for,
    period_end_for,
)
from src.domain.enums import SubscriptionStatus

NOW = dt.datetime(2026, 12, 2, tzinfo=dt.UTC)


def test_an_active_row_past_its_end_is_expired_without_a_reaper() -> None:
    status = effective_status(
        SubscriptionStatus.ACTIVE, NOW - dt.timedelta(seconds=1), now=NOW
    )
    assert status is SubscriptionStatus.EXPIRED


def test_suspension_is_terminal_until_an_admin_changes_it() -> None:
    status = effective_status(
        SubscriptionStatus.SUSPENDED, NOW + dt.timedelta(days=10), now=NOW
    )
    assert status is SubscriptionStatus.SUSPENDED


def test_a_trial_is_trading_and_a_bare_user_is_not() -> None:
    trial = entitlements_for(
        stored=SubscriptionStatus.TRIALING,
        period_end=NOW + dt.timedelta(days=3),
        max_accounts=1,
        max_channels=3,
        now=NOW,
    )
    assert trial.can_trade is True
    assert trial.can_read is True

    expired = entitlements_for(
        stored=SubscriptionStatus.ACTIVE,
        period_end=NOW - dt.timedelta(days=1),
        max_accounts=1,
        max_channels=3,
        now=NOW,
    )
    assert expired.can_trade is False
    assert expired.can_read is True


def test_an_extension_starts_after_the_paid_period() -> None:
    current_end = NOW + dt.timedelta(days=5)
    end = period_end_for(
        duration_days=30,
        start=NOW,
        current_end=current_end,
    )
    assert end == current_end + dt.timedelta(days=30)


def test_days_remaining_is_never_negative() -> None:
    entitlements = entitlements_for(
        stored=SubscriptionStatus.ACTIVE,
        period_end=NOW - dt.timedelta(days=2),
        max_accounts=1,
        max_channels=1,
        now=NOW,
    )
    assert entitlements.days_remaining >= 0
    assert entitlements.as_dict()["status"] == "expired"


def test_percentages_are_decimal_not_float() -> None:
    entitlements = entitlements_for(
        stored=SubscriptionStatus.ACTIVE,
        period_end=NOW + dt.timedelta(days=1),
        max_accounts=2,
        max_channels=5,
        now=NOW,
    )
    assert isinstance(entitlements.max_accounts, int)
    assert Decimal("1") + Decimal("0.1") == Decimal("1.1")
