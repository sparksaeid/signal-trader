"""Exchange accounts and their balance history.

Multi-account is a first-class requirement, not a later addition: one signal can
fan out to several accounts, each with its own keys, its own risk profile and its
own health. Every reference project had a single set of API keys in ``.env``,
which made "which account did this trade happen on" an unanswerable question.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Amount, Label, Timestamp, Usd, enum_column
from src.domain.enums import (
    BreakerState,
    Environment,
    ExchangeCode,
    HealthStatus,
    InstrumentKind,
    MarginMode,
    PositionMode,
    VenueKind,
)


class ExchangeAccount(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """One set of API credentials on one venue.

    Credentials are stored as AES-256-GCM ciphertext under a master key that
    lives only in the environment (see :mod:`src.security.crypto`). A stolen
    database dump therefore contains nothing usable -- which is also why a
    restore is useless without the key, and why the key needs a backup that is
    not on the same machine.
    """

    __tablename__ = "exchange_account"
    __table_args__ = (
        UniqueConstraint("owner_id", "label", name="uq_exchange_account_owner_id_label"),
        # The same key cannot be added twice *for the same environment*, even
        # under a different label. The fingerprint is a hash, never the key.
        #
        # ``environment`` is part of it because on BingX one set of credentials
        # serves both: ``set_sandbox_mode(True)`` swaps the hostname to
        # ``open-api-vst.bingx.com`` and the very same key trades virtual VST
        # there. Demo and live are still two account *rows*, because they are
        # two different places -- separate balances, separate positions,
        # separate order history, and conflating them would corrupt every
        # report -- but they legitimately share one credential.
        #
        # Without ``environment`` here the schema forbade exactly the setup the
        # venue is built for: an owner with one BingX key could register it for
        # demo or for live, never both, and the second attempt failed on a
        # constraint that looked like it was catching a duplicate.
        UniqueConstraint(
            "owner_id",
            "exchange_code",
            "environment",
            "key_fingerprint",
            # Kept under 63 characters: Postgres truncates longer identifiers,
            # so a name that only fits in Python drifts from the one the
            # database actually has.
            name="uq_exchange_account_owner_exchange_env_fingerprint",
        ),
        CheckConstraint("default_leverage >= 1", name="default_leverage_min"),
        CheckConstraint("key_version >= 1", name="key_version_min"),
        # A paper account must not carry live credentials, and a live account
        # must not masquerade as paper.
        CheckConstraint(
            "(exchange_code = 'paper') = (environment = 'paper')",
            name="paper_code_matches_paper_environment",
        ),
    )

    label: Mapped[str] = mapped_column(Label, nullable=False)
    exchange_code: Mapped[ExchangeCode] = mapped_column(
        enum_column(ExchangeCode, name="exchange_code"), nullable=False
    )
    environment: Mapped[Environment] = mapped_column(
        enum_column(Environment, name="environment"),
        nullable=False,
        default=Environment.PAPER,
        server_default=Environment.PAPER.value,
    )
    #: The family of venue. `CRYPTO_PERP` is the existing BingX path; `MT5` is
    #: a broker account reached through the Signal Trader bridge. The adapter pool
    #: builds the right port implementation from this value.
    venue_kind: Mapped[VenueKind] = mapped_column(
        enum_column(VenueKind, name="venue_kind"),
        nullable=False,
        default=VenueKind.CRYPTO_PERP,
        server_default=VenueKind.CRYPTO_PERP.value,
    )
    #: What the account actually trades. Null until the adapter reports it; the
    #: risk engine refuses to size an account whose instrument kind is unknown.
    instrument_kind: Mapped[InstrumentKind | None] = mapped_column(
        enum_column(InstrumentKind, name="instrument_kind")
    )

    # ----------------------------------------------------------- credentials
    api_key_ct: Mapped[bytes | None] = mapped_column(LargeBinary)
    api_secret_ct: Mapped[bytes | None] = mapped_column(LargeBinary)
    api_passphrase_ct: Mapped[bytes | None] = mapped_column(LargeBinary)
    #: Bumped by the rotation script; also part of the encryption AAD, so
    #: ciphertext from one version cannot be replayed under another.
    key_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    #: Truncated SHA-256 of the API key. Lets the UI show which key is configured,
    #: and lets the unique constraint above work, without storing the key.
    key_fingerprint: Mapped[str | None] = mapped_column(String(32))

    # --------------------------------------------------------------- routing
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    #: Lower first, when an action has to pick one account.
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default=text("100")
    )
    risk_profile_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("risk_profile.id", ondelete="SET NULL")
    )

    # ------------------------------------------------------- venue behaviour
    margin_mode: Mapped[MarginMode] = mapped_column(
        enum_column(MarginMode, name="account_margin_mode"),
        nullable=False,
        default=MarginMode.ISOLATED,
        server_default=MarginMode.ISOLATED.value,
    )
    position_mode: Mapped[PositionMode] = mapped_column(
        enum_column(PositionMode, name="position_mode"),
        nullable=False,
        default=PositionMode.ONEWAY,
        server_default=PositionMode.ONEWAY.value,
    )
    #: The leverage a *new* venue account is set up with, not the leverage a
    #: trade uses.
    #:
    #: Nothing on the trade path reads this. `Executor._apply_venue_settings`
    #: sends `plan.sizing.leverage`, which the planner derived -- ADR-010: the
    #: planner is the only sizing path, and a second authority on leverage is
    #: exactly what that rule exists to prevent. Same for `margin_mode` above,
    #: which the executor takes from the risk profile.
    #:
    #: They were displayed on the account card as though they governed
    #: something. They no longer are.
    default_leverage: Mapped[int] = mapped_column(
        Integer, nullable=False, default=5, server_default=text("5")
    )

    #: Written by the runtime capability probe during onboarding. Overrides the
    #: static per-venue capability table, so a venue that turns out to support
    #: native stops is upgraded permanently rather than by editing code.
    capability_overrides: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )

    # ---------------------------------------------------------------- health
    health_status: Mapped[HealthStatus] = mapped_column(
        enum_column(HealthStatus, name="health_status"),
        nullable=False,
        default=HealthStatus.UNKNOWN,
        server_default=HealthStatus.UNKNOWN.value,
    )
    health_error: Mapped[str | None] = mapped_column(Text)
    last_health_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    #: An open breaker denies new trades on *this account only*; the others keep
    #: trading. A venue outage should not be a system outage.
    breaker_state: Mapped[BreakerState] = mapped_column(
        enum_column(BreakerState, name="breaker_state"),
        nullable=False,
        default=BreakerState.CLOSED,
        server_default=BreakerState.CLOSED.value,
    )
    breaker_opened_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    consecutive_failures: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )

    @property
    def is_paper(self) -> bool:
        return self.environment is Environment.PAPER

    @property
    def is_tradable(self) -> bool:
        """Fail closed: only an enabled, healthy account with a closed breaker."""
        return (
            self.is_enabled
            and self.breaker_state is BreakerState.CLOSED
            and self.health_status in (HealthStatus.HEALTHY, HealthStatus.DEGRADED)
        )


class BalanceSnapshot(Base, IdMixin, OwnerScopedMixin):
    """Point-in-time balance, one row per asset.

    Kept as history rather than a single mutable row so the equity curve is real
    data rather than something reconstructed from trades, and so a discrepancy
    between our P&L and the venue's balance is visible instead of assumed away.
    """

    __tablename__ = "balance_snapshot"
    __table_args__ = (
        Index(
            "ix_balance_snapshot_exchange_account_id_taken_at",
            "exchange_account_id",
            "taken_at",
            postgresql_using="btree",
        ),
    )

    exchange_account_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="CASCADE"), nullable=False
    )
    asset: Mapped[str] = mapped_column(String(24), nullable=False, default="USDT")

    free: Mapped[Decimal] = mapped_column(Amount, nullable=False)
    used: Mapped[Decimal] = mapped_column(Amount, nullable=False)
    total: Mapped[Decimal] = mapped_column(Amount, nullable=False)
    #: Total plus unrealised P&L: the number position sizing must use.
    equity_usd: Mapped[Decimal | None] = mapped_column(Usd)

    taken_at: Mapped[dt.datetime] = mapped_column(
        Timestamp, nullable=False, server_default=text("now()")
    )
