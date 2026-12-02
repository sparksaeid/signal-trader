"""The owner, and process-wide system state."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    String,
    Text,
    false,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, TimestampMixin
from src.db.types import Ratio, Timestamp, enum_column
from src.domain.enums import ChannelMode, Language, Role, UserStatus


class Owner(Base, IdMixin, TimestampMixin):
    """The single person this system trades for.

    Modelled as a table rather than a constant because every other table carries
    ``owner_id``, and a foreign key is what turns "remember to scope this query"
    into something the database can enforce. It also leaves the door open to a
    second owner without a migration, should that ever be wanted.
    """

    __tablename__ = "owner"

    telegram_user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, unique=True)
    username: Mapped[str | None] = mapped_column(String(64))
    first_name: Mapped[str | None] = mapped_column(String(128))

    language: Mapped[Language] = mapped_column(
        enum_column(Language, name="language"),
        nullable=False,
        default=Language.FA,
        server_default=Language.FA.value,
    )
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, default="Asia/Tehran", server_default="Asia/Tehran"
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )

    # --------------------------------------------------------------- platform
    #: `USER` is the default and can only trade its own tenant. `ADMIN` adds the
    #: platform routes; the role is re-read from this row on every request.
    role: Mapped[Role] = mapped_column(
        enum_column(Role, name="owner_role"),
        nullable=False,
        default=Role.USER,
        server_default=Role.USER.value,
    )
    #: `ACTIVE` is the only status that may authenticate. `SUSPENDED` keeps the
    #: row and its history readable by an admin but refuses the user.
    status: Mapped[UserStatus] = mapped_column(
        enum_column(UserStatus, name="user_status"),
        nullable=False,
        default=UserStatus.ACTIVE,
        server_default=UserStatus.ACTIVE.value,
    )
    photo_url: Mapped[str | None] = mapped_column(String(512))
    last_seen_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    trial_started_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    trial_ends_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)

    @property
    def is_admin(self) -> bool:
        return self.role is Role.ADMIN

    @property
    def is_usable(self) -> bool:
        """Fail closed: only an active, non-deleted user may use the platform."""
        return self.status is UserStatus.ACTIVE and self.is_active


class SystemState(Base, TimestampMixin):
    """One row, holding the global kill switch.

    Persisted rather than held in memory on purpose: a kill switch that clears
    itself on restart is not a kill switch. If the operator stopped trading and
    the process crashed, trading must still be stopped when it comes back.
    """

    __tablename__ = "system_state"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    #: Fixed at 1. The CHECK is what makes "one row" a schema fact.
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False, default=1)

    trading_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    kill_switch_engaged: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    kill_switch_reason: Mapped[str | None] = mapped_column(Text)
    engaged_at: Mapped[dt.datetime | None] = mapped_column(Timestamp)
    #: Who or what engaged it: an owner action, or the name of the task that failed.
    engaged_by: Mapped[str | None] = mapped_column(String(64))

    #: A softer stop with an expiry, for "pause for an hour" without a full halt.
    soft_pause_until: Mapped[dt.datetime | None] = mapped_column(Timestamp)

    #: The owner's arm for real money, and the *second* of two gates.
    #:
    #: The first is deployment configuration (``settings.trading.live_enabled``),
    #: which needs a restart and belongs to whoever runs the box. This one
    #: belongs to the owner and is a tap. Both must be true before a signal may
    #: reach a live account.
    #:
    #: Persisted for the same reason the kill switch is: an arm that clears
    #: itself on restart is a control nobody can trust, and one that *survives*
    #: as armed after a crash is worse. It defaults to false, so the answer
    #: after any restart is the safe one until the owner says otherwise.
    live_trading_armed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    @property
    def is_trading_allowed(self) -> bool:
        """Fail closed: anything unexpected here means no trading.

        Note this is only the *global* gate. Per-account and per-signal gates
        live in the risk engine and are evaluated separately.
        """
        if self.kill_switch_engaged or not self.trading_enabled:
            return False
        if self.soft_pause_until is not None:
            return dt.datetime.now(dt.UTC) >= self.soft_pause_until
        return True


class OwnerDefaults(Base, TimestampMixin):
    """What a newly-added channel inherits, and what an override falls back to.

    Kept apart from :class:`Owner` because that table is *identity* and this one
    is *policy*. They change for different reasons and at different rates, and
    "reset my defaults" should not be a statement about who the owner is.

    Every column here is the tail of a resolution chain::

        routing row  ->  channel  ->  these defaults

    A channel that has never been touched stores ``NULL`` at every level and
    resolves down to this row. That is deliberate and it is the whole design:
    the reference project instead **copied** its defaults onto each channel at
    insert time, which has two consequences. Changing a default later leaves
    every existing channel on the old value -- which is not what the word
    default means. And nothing afterwards can distinguish *"the owner chose
    5x"* from *"5x happened to be the default the day this channel was added"*,
    which makes "reset this channel to the default" an operation that cannot
    exist.
    """

    __tablename__ = "owner_defaults"
    __table_args__ = (
        CheckConstraint("default_size_multiplier > 0", name="default_size_multiplier_positive"),
    )

    owner_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("owner.id", ondelete="CASCADE"), primary_key=True
    )

    #: The mode a newly-added channel starts in.
    #:
    #: Defaults to MONITORING, and that default is a safety property rather than
    #: a preference: adding a channel is one tap, and the failure mode of
    #: guessing wrong here is a live position on an unvetted channel.
    default_channel_mode: Mapped[ChannelMode] = mapped_column(
        enum_column(ChannelMode, name="channel_mode"),
        nullable=False,
        default=ChannelMode.MONITORING,
        server_default=ChannelMode.MONITORING.value,
    )

    #: Which account each mode routes to.
    #:
    #: Named explicitly rather than discovered by scanning for "an account whose
    #: environment is testnet". Once there are two demo accounts, a scan picks
    #: one of them by an ordering nobody chose, and the first sign of it is a
    #: trade on the wrong account.
    monitoring_account_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="SET NULL")
    )
    trading_account_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("exchange_account.id", ondelete="SET NULL")
    )

    default_risk_profile_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("risk_profile.id", ondelete="SET NULL")
    )
    #: Scales every resolved position unless a channel or routing row says otherwise.
    default_size_multiplier: Mapped[Decimal] = mapped_column(
        Ratio, nullable=False, default=Decimal("1"), server_default=text("1")
    )
    #: Whether a signal similar to one already holding a slot opens a second
    #: position. The global half of the switch; a channel may override it with
    #: its own non-NULL column. Off is the default because parallel same-side
    #: positions net into one venue position, and that is a thing to opt into.
    allow_parallel_same_symbol: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )

    #: Notification kinds the owner has switched off, by name.
    #:
    #: A list of the *muted* ones rather than of the wanted ones, and that is
    #: the load-bearing choice: a kind added in a later version is delivered by
    #: default. The other way round, every new alert would arrive silenced for
    #: every existing owner, and nobody would know a new one existed.
    #:
    #: Only names in :data:`~src.domain.enums.SILENCEABLE` have any effect --
    #: see there for why an unprotected position cannot be switched off.
    muted_notifications: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
