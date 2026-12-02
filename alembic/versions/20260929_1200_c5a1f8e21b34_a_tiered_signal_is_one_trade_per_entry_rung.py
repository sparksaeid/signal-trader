"""a tiered signal is one trade per entry rung

Three changes, one decision: the client's reading of a two-entry signal is two
*trades*, each with the signal's own stop and targets and its share of the risk
budget -- not two legs of one position.

* ``trade.entry_seq`` -- which rung of the signal this trade is, 1-based.
  Backfilled to 1: every row before this change is a whole-signal trade, which
  is rung 1 by definition.
* The two uniqueness constraints gain the rung. ``uq_trade_open_slot`` keyed on
  (account, symbol, side) made a second trade of the same signal impossible at
  the database level -- the exact thing the split needs to do -- and it also
  enforced, silently, that similar signals could never hold parallel positions.
  That second behaviour is now the owner's switch
  (``allow_parallel_same_symbol``, below), and the index keeps only the part a
  database is for: the same signal, same rung, cannot open twice in a race.
* ``allow_parallel_same_symbol`` on ``owner_defaults`` (the global default) and
  ``channel`` (the per-channel override, NULL = inherit) -- the switch the
  client asked for, at both levels, resolved through the existing routing
  chain.

Revision ID: c5a1f8e21b34
Revises: ec30c4fb4c81
Create Date: 2026-09-29 12:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c5a1f8e21b34"
down_revision: str | None = "ec30c4fb4c81"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Mirrors ``ACTIVE_TRADE_STATUSES`` in ``src.domain.enums``; the model renders
#: the same list, so a drift here fails the model-level tests first.
_ACTIVE = (
    "'closing', 'emergency_closing', 'open', 'opening', "
    "'pending', 'protection_failed', 'scaling_out'"
)


def upgrade() -> None:
    op.add_column(
        "trade",
        sa.Column("entry_seq", sa.SmallInteger(), nullable=False, server_default=sa.text("1")),
    )
    op.create_check_constraint("entry_seq_min", "trade", "entry_seq >= 1")

    op.drop_constraint("uq_trade_parsed_signal_id_exchange_account_id", "trade", type_="unique")
    op.create_unique_constraint(
        "uq_trade_parsed_signal_id_exchange_account_id_entry_seq",
        "trade",
        ["parsed_signal_id", "exchange_account_id", "entry_seq"],
    )
    op.drop_index("uq_trade_open_slot", table_name="trade")
    op.create_index(
        "uq_trade_open_slot",
        "trade",
        ["exchange_account_id", "symbol", "side", "parsed_signal_id", "entry_seq"],
        unique=True,
        postgresql_where=sa.text(f"status IN ({_ACTIVE})"),
    )

    op.add_column(
        "owner_defaults",
        sa.Column(
            "allow_parallel_same_symbol",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column("channel", sa.Column("allow_parallel_same_symbol", sa.Boolean(), nullable=True))


def downgrade() -> None:
    # Failing on parallel rows is the downgrade telling the truth: pre-split
    # rules allow one trade per (signal, account) and one position per slot,
    # and rows this upgrade made legal cannot be represented under them.
    op.drop_column("channel", "allow_parallel_same_symbol")
    op.drop_column("owner_defaults", "allow_parallel_same_symbol")

    op.drop_index("uq_trade_open_slot", table_name="trade")
    op.create_index(
        "uq_trade_open_slot",
        "trade",
        ["exchange_account_id", "symbol", "side"],
        unique=True,
        postgresql_where=sa.text(f"status IN ({_ACTIVE})"),
    )
    op.drop_constraint(
        "uq_trade_parsed_signal_id_exchange_account_id_entry_seq", "trade", type_="unique"
    )
    op.create_unique_constraint(
        "uq_trade_parsed_signal_id_exchange_account_id",
        "trade",
        ["parsed_signal_id", "exchange_account_id"],
    )

    op.drop_constraint("entry_seq_min", "trade", type_="check")
    op.drop_column("trade", "entry_seq")
