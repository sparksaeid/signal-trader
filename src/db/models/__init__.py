"""SQLAlchemy models.

Every model module must be imported here. Alembic autogenerate only sees tables
registered on ``Base.metadata``, so a model that is not imported is a table that
silently never gets a migration -- and then a production deploy that half works.
``tests/unit/test_models_are_registered.py`` checks that this list is complete.
"""

from __future__ import annotations

from src.db.base import Base
from src.db.models.account import BalanceSnapshot, ExchangeAccount
from src.db.models.billing import Payment, Subscription, SubscriptionPlan
from src.db.models.bot import BotDialogState
from src.db.models.channel import Channel, ChannelAccountRouting
from src.db.models.llm import LlmProvider
from src.db.models.message import RawMessage
from src.db.models.mt5 import Mt5Command, Mt5Event, Mt5Link
from src.db.models.ops import (
    AuditLog,
    DailyCounter,
    DailyStat,
    IdempotencyKey,
    NotificationOutbox,
    SymbolCache,
)
from src.db.models.order import ExchangeOrder, Fill
from src.db.models.owner import Owner, OwnerDefaults, SystemState
from src.db.models.risk_profile import DEFAULT_TRAILING_RULES, RiskProfile
from src.db.models.signal import ParsedSignal, SignalTarget
from src.db.models.telegram import TelegramSession
from src.db.models.trade import PositionLeg, Trade

__all__ = [
    "DEFAULT_TRAILING_RULES",
    "AuditLog",
    "BalanceSnapshot",
    "Base",
    "BotDialogState",
    "Channel",
    "ChannelAccountRouting",
    "DailyCounter",
    "DailyStat",
    "ExchangeAccount",
    "ExchangeOrder",
    "Fill",
    "IdempotencyKey",
    "LlmProvider",
    "Mt5Command",
    "Mt5Event",
    "Mt5Link",
    "NotificationOutbox",
    "Owner",
    "OwnerDefaults",
    "ParsedSignal",
    "Payment",
    "PositionLeg",
    "RawMessage",
    "RiskProfile",
    "SignalTarget",
    "Subscription",
    "SubscriptionPlan",
    "SymbolCache",
    "SystemState",
    "TelegramSession",
    "Trade",
]
