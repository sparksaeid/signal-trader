"""multi-tenant platform: users, subscriptions, Telegram sessions and MT5 links

Additive migration for the Signal Trader v1 platform. The trading tables keep
their shape; the new tables and columns make one deployment serve many tenants.

Revision ID: a1b2c3d4e5f6
Revises: c5a1f8e21b34
Create Date: 2026-12-02 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a1b2c3d4e5f6"
down_revision: str | None = "c5a1f8e21b34"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ---------------------------------------------------------------- owner
    op.add_column(
        "owner",
        sa.Column("role", sa.String(length=32), nullable=False, server_default="user"),
    )
    op.add_column(
        "owner",
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
    )
    op.add_column("owner", sa.Column("photo_url", sa.String(length=512), nullable=True))
    op.add_column("owner", sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "owner", sa.Column("trial_started_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("owner", sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        "ck_owner_role", "owner", "role IN ('user', 'admin')"
    )
    op.create_check_constraint(
        "ck_owner_status", "owner", "status IN ('active', 'suspended', 'deleted')"
    )

    # ------------------------------------------------------------ audit actor
    op.add_column("audit_log", sa.Column("actor_owner_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_audit_log_actor_owner_id_owner",
        "audit_log",
        "owner",
        ["actor_owner_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # --------------------------------------------------------------- account
    op.add_column(
        "exchange_account",
        sa.Column("venue_kind", sa.String(length=32), nullable=False, server_default="crypto_perp"),
    )
    op.add_column(
        "exchange_account",
        sa.Column("instrument_kind", sa.String(length=32), nullable=True),
    )
    op.create_check_constraint(
        "ck_exchange_account_venue_kind",
        "exchange_account",
        "venue_kind IN ('crypto_perp', 'mt5')",
    )
    op.create_check_constraint(
        "ck_exchange_account_instrument_kind",
        "exchange_account",
        "instrument_kind IS NULL OR instrument_kind IN ('crypto_perp', 'forex', 'metal', 'index')",
    )

    # ------------------------------------------------------------- plans
    op.create_table(
        "subscription_plan",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("name_fa", sa.String(length=120), nullable=False),
        sa.Column("name_en", sa.String(length=120), nullable=False),
        sa.Column("duration_days", sa.Integer(), nullable=False),
        sa.Column("price_usd", sa.Numeric(24, 8), nullable=False, server_default="0"),
        sa.Column("max_accounts", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("max_channels", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("is_trial", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_subscription_plan"),
        sa.UniqueConstraint("code", name="uq_subscription_plan_code"),
        sa.CheckConstraint("duration_days > 0", name="ck_subscription_plan_duration_positive"),
        sa.CheckConstraint("price_usd >= 0", name="ck_subscription_plan_price_non_negative"),
        sa.CheckConstraint("max_accounts > 0", name="ck_subscription_plan_max_accounts_positive"),
        sa.CheckConstraint("max_channels > 0", name="ck_subscription_plan_max_channels_positive"),
    )

    # ---------------------------------------------------------- subscription
    op.create_table(
        "subscription",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column("plan_id", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=32), nullable=False, server_default="admin"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=True),
        sa.Column("canceled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_subscription"),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["owner.id"], ondelete="CASCADE", name="fk_subscription_owner_id_owner"
        ),
        sa.ForeignKeyConstraint(
            ["plan_id"],
            ["subscription_plan.id"],
            ondelete="RESTRICT",
            name="fk_subscription_plan_id_subscription_plan",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["owner.id"],
            ondelete="SET NULL",
            name="fk_subscription_created_by_owner",
        ),
        sa.CheckConstraint("period_end > period_start", name="ck_subscription_period_ordered"),
        sa.CheckConstraint(
            "status IN ('trialing', 'active', 'expired', 'suspended', 'canceled')",
            name="ck_subscription_status",
        ),
    )
    op.create_index("ix_subscription_owner_id", "subscription", ["owner_id"])
    op.create_index("ix_subscription_owner_period", "subscription", ["owner_id", "period_end"])
    op.create_index(
        "uq_subscription_one_live_per_owner",
        "subscription",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('trialing', 'active')"),
    )

    # --------------------------------------------------------------- payment
    op.create_table(
        "payment",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column("subscription_id", sa.BigInteger(), nullable=True),
        sa.Column("amount", sa.Numeric(24, 8), nullable=False),
        sa.Column("currency", sa.String(length=12), nullable=False, server_default="USD"),
        sa.Column("method", sa.String(length=32), nullable=False, server_default="manual"),
        sa.Column("reference", sa.String(length=200), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("recorded_by", sa.BigInteger(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_payment"),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["owner.id"], ondelete="CASCADE", name="fk_payment_owner_id_owner"
        ),
        sa.ForeignKeyConstraint(
            ["subscription_id"],
            ["subscription.id"],
            ondelete="SET NULL",
            name="fk_payment_subscription_id_subscription",
        ),
        sa.ForeignKeyConstraint(
            ["recorded_by"], ["owner.id"], ondelete="SET NULL", name="fk_payment_recorded_by_owner"
        ),
        sa.CheckConstraint("amount >= 0", name="ck_payment_amount_non_negative"),
    )
    op.create_index("ix_payment_owner_id", "payment", ["owner_id"])
    op.create_index("ix_payment_owner_received", "payment", ["owner_id", "received_at"])

    # -------------------------------------------------------- telegram_session
    op.create_table(
        "telegram_session",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column("phone", sa.String(length=32), nullable=False),
        sa.Column("session_ct", sa.LargeBinary(), nullable=False),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_telegram_session"),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["owner.id"],
            ondelete="CASCADE",
            name="fk_telegram_session_owner_id_owner",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'connected', 'error', 'revoked')",
            name="ck_telegram_session_status",
        ),
    )
    op.create_index("ix_telegram_session_owner_id", "telegram_session", ["owner_id"])
    op.create_index("ix_telegram_session_status", "telegram_session", ["status"])
    op.create_index(
        "uq_telegram_session_one_live_per_owner",
        "telegram_session",
        ["owner_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'connected', 'error')"),
    )

    # ----------------------------------------------------------------- mt5
    op.create_table(
        "mt5_link",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column("exchange_account_id", sa.BigInteger(), nullable=False),
        sa.Column("mode", sa.String(length=32), nullable=False, server_default="hosted"),
        sa.Column("password_ct", sa.LargeBinary(), nullable=True),
        sa.Column("key_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("terminal_build", sa.Integer(), nullable=True),
        sa.Column("broker_company", sa.String(length=200), nullable=True),
        sa.Column("login", sa.BigInteger(), nullable=True),
        sa.Column("server", sa.String(length=200), nullable=True),
        sa.Column("currency", sa.String(length=12), nullable=True),
        sa.Column("hedging", sa.Boolean(), nullable=True),
        sa.Column("symbols_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("account_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("wine_prefix", sa.String(length=256), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_seq", sa.BigInteger(), nullable=False, server_default="1"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_mt5_link"),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["owner.id"], ondelete="CASCADE", name="fk_mt5_link_owner_id_owner"
        ),
        sa.ForeignKeyConstraint(
            ["exchange_account_id"],
            ["exchange_account.id"],
            ondelete="CASCADE",
            name="fk_mt5_link_exchange_account_id_exchange_account",
        ),
        sa.UniqueConstraint("exchange_account_id", name="uq_mt5_link_exchange_account_id"),
        sa.CheckConstraint("key_version >= 1", name="ck_mt5_link_key_version_min"),
        sa.CheckConstraint(
            "status IN ('pending', 'provisioning', 'connected', 'degraded', 'revoked')",
            name="ck_mt5_link_status",
        ),
        sa.CheckConstraint("mode IN ('hosted', 'metaapi')", name="ck_mt5_link_mode"),
    )
    op.create_index("ix_mt5_link_owner_id", "mt5_link", ["owner_id"])
    op.create_index("ix_mt5_link_status", "mt5_link", ["status"])

    op.create_table(
        "mt5_command",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column("link_id", sa.BigInteger(), nullable=False),
        sa.Column("command_uid", postgresql.UUID(as_uuid=False), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("trade_id", sa.BigInteger(), nullable=True),
        sa.Column("order_id", sa.BigInteger(), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.PrimaryKeyConstraint("id", name="pk_mt5_command"),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["owner.id"], ondelete="CASCADE", name="fk_mt5_command_owner_id_owner"
        ),
        sa.ForeignKeyConstraint(
            ["link_id"], ["mt5_link.id"], ondelete="CASCADE", name="fk_mt5_command_link_id_mt5_link"
        ),
        sa.ForeignKeyConstraint(
            ["trade_id"], ["trade.id"], ondelete="SET NULL", name="fk_mt5_command_trade_id_trade"
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["exchange_order.id"],
            ondelete="SET NULL",
            name="fk_mt5_command_order_id_exchange_order",
        ),
        sa.UniqueConstraint("link_id", "seq", name="uq_mt5_command_link_id_seq"),
        sa.UniqueConstraint("command_uid", name="uq_mt5_command_command_uid"),
        sa.CheckConstraint("attempts >= 0", name="ck_mt5_command_attempts_non_negative"),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'ok', 'rejected', 'error', 'unknown', 'expired')",
            name="ck_mt5_command_status",
        ),
        sa.CheckConstraint(
            "kind IN ('open', 'modify', 'close', 'cancel', 'sync_account', 'sync_symbols', 'ping')",
            name="ck_mt5_command_kind",
        ),
    )
    op.create_index("ix_mt5_command_owner_id", "mt5_command", ["owner_id"])
    op.create_index("ix_mt5_command_poll", "mt5_command", ["link_id", "status", "created_at"])
    op.create_index("ix_mt5_command_owner_trade", "mt5_command", ["owner_id", "trade_id"])

    op.create_table(
        "mt5_event",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column("link_id", sa.BigInteger(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_mt5_event"),
        sa.ForeignKeyConstraint(
            ["owner_id"], ["owner.id"], ondelete="CASCADE", name="fk_mt5_event_owner_id_owner"
        ),
        sa.ForeignKeyConstraint(
            ["link_id"], ["mt5_link.id"], ondelete="CASCADE", name="fk_mt5_event_link_id_mt5_link"
        ),
        sa.CheckConstraint(
            "kind IN ('heartbeat', 'position', 'deal', 'account', 'symbol', 'error')",
            name="ck_mt5_event_kind",
        ),
    )
    op.create_index("ix_mt5_event_owner_id", "mt5_event", ["owner_id"])
    op.create_index(
        "ix_mt5_event_link_kind_received", "mt5_event", ["link_id", "kind", "received_at"]
    )


def downgrade() -> None:
    op.drop_table("mt5_event")
    op.drop_table("mt5_command")
    op.drop_table("mt5_link")
    op.drop_table("telegram_session")
    op.drop_table("payment")
    op.drop_table("subscription")
    op.drop_table("subscription_plan")

    op.drop_constraint(
        "ck_exchange_account_instrument_kind", "exchange_account", type_="check"
    )
    op.drop_constraint("ck_exchange_account_venue_kind", "exchange_account", type_="check")
    op.drop_column("exchange_account", "instrument_kind")
    op.drop_column("exchange_account", "venue_kind")

    op.drop_constraint("fk_audit_log_actor_owner_id_owner", "audit_log", type_="foreignkey")
    op.drop_column("audit_log", "actor_owner_id")

    op.drop_constraint("ck_owner_status", "owner", type_="check")
    op.drop_constraint("ck_owner_role", "owner", type_="check")
    op.drop_column("owner", "trial_ends_at")
    op.drop_column("owner", "trial_started_at")
    op.drop_column("owner", "last_seen_at")
    op.drop_column("owner", "photo_url")
    op.drop_column("owner", "status")
    op.drop_column("owner", "role")
