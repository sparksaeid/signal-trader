"""arming live trading, and recording why a signal went nowhere

Two columns, both about the same gap: the system made a decision and kept it to
itself.

``system_state.live_trading_armed`` is the owner's arm for real money. The
Mini App has had a press-and-hold control for it since phase 7 and it was
``useState(false)`` -- it lit up, it toasted, and it changed nothing. The
deployment-level permission stays in configuration (``SST_TRADING__LIVE_ENABLED``);
this is the half the owner holds, and both must be true. It defaults to
**false**, so an existing installation comes back disarmed rather than
inheriting an arm nobody granted.

``parsed_signal.route_denial_code`` is why a signal reached no account at all.
The router already computed it -- ``no_account_for_mode``, ``channel_disabled``,
``routing_disabled`` -- and logged it, and the executor then returned an empty
list. With no trade row there is no outcome, so the Mini App had nothing to draw
and rendered the signal as "refused" with no reason, which is the one thing the
signals screen exists to answer.

Revision ID: b4c71a2f8e35
Revises: e6fec3e8e619
Create Date: 2026-09-08 09:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b4c71a2f8e35"
down_revision: str | None = "e6fec3e8e619"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Fail closed. `server_default` rather than only a Python default, so the
    # row that already exists gets the value too -- a singleton table is not
    # rewritten by the ORM just because a new attribute appeared.
    op.add_column(
        "system_state",
        sa.Column(
            "live_trading_armed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "parsed_signal",
        sa.Column("route_denial_code", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "parsed_signal",
        sa.Column("route_denial_detail", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("parsed_signal", "route_denial_detail")
    op.drop_column("parsed_signal", "route_denial_code")
    op.drop_column("system_state", "live_trading_armed")
