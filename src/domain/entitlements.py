"""Pure subscription arithmetic.

The database stores a period and a status. This module decides what that means
at a moment in time, without importing SQLAlchemy or reading a clock. The API,
the trading gate and the reaper all call the same functions, so "active" cannot
mean three different things in three places.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from src.domain.enums import SubscriptionStatus

ZERO = 0


@dataclass(frozen=True, slots=True)
class Entitlements:
    """What a user may do right now."""

    status: SubscriptionStatus | None
    period_end: dt.datetime | None
    max_accounts: int
    max_channels: int
    can_trade: bool
    can_read: bool = True

    @property
    def is_active(self) -> bool:
        return self.can_trade

    @property
    def days_remaining(self) -> int:
        if self.period_end is None:
            return 0
        remaining = self.period_end - dt.datetime.now(dt.UTC)
        return max(0, remaining.days)

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status.value if self.status else None,
            "period_end": self.period_end.isoformat() if self.period_end else None,
            "max_accounts": self.max_accounts,
            "max_channels": self.max_channels,
            "can_trade": self.can_trade,
            "can_read": self.can_read,
            "days_remaining": self.days_remaining,
        }


NONE = Entitlements(
    status=None,
    period_end=None,
    max_accounts=0,
    max_channels=0,
    can_trade=False,
    can_read=True,
)


def effective_status(
    stored: SubscriptionStatus,
    period_end: dt.datetime,
    *,
    now: dt.datetime | None = None,
) -> SubscriptionStatus:
    """The status a user actually has, not the status last written.

    A row left as ACTIVE past its period is EXPIRED the moment the clock passes
    the end. The reaper writes that back eventually; the gate cannot wait for a
    background job to be honest about it.
    """
    if stored in (
        SubscriptionStatus.SUSPENDED,
        SubscriptionStatus.CANCELED,
        SubscriptionStatus.EXPIRED,
    ):
        return stored
    moment = now or dt.datetime.now(dt.UTC)
    if period_end <= moment:
        return SubscriptionStatus.EXPIRED
    return stored


def entitlements_for(
    *,
    stored: SubscriptionStatus,
    period_end: dt.datetime,
    max_accounts: int,
    max_channels: int,
    now: dt.datetime | None = None,
) -> Entitlements:
    status = effective_status(stored, period_end, now=now)
    return Entitlements(
        status=status,
        period_end=period_end,
        max_accounts=max_accounts,
        max_channels=max_channels,
        can_trade=status in (SubscriptionStatus.TRIALING, SubscriptionStatus.ACTIVE),
        can_read=True,
    )


def period_end_for(
    *,
    duration_days: int,
    start: dt.datetime,
    current_end: dt.datetime | None = None,
) -> dt.datetime:
    """The end of a grant or extension.

    An extension starts at the later of now and the current end, so a user who
    renews early does not lose the days they already paid for.
    """
    base = start
    if current_end is not None and current_end > base:
        base = current_end
    return base + dt.timedelta(days=duration_days)
