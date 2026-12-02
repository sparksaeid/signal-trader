"""a signal says whether it enters at market

``parsed_signal.entry_type`` is what the channel asked for: ``market`` (enter
now), ``limit`` (enter at the written price) or null (the message did not say).

The parser already worked this out -- ``Extraction.order_type`` -- and then
dropped it on the floor: nothing stored it, so the executor rebuilt the signal
from the row without it and refused every market signal as "the signal carries
no entry price". On the client's channels that was the most common refusal of
the week ("📊MARKET : 11.33", "Entry: market", "Entry range : Market + 2407").

Nullable, and no backfill: a row parsed before this column existed has no
answer, and "unknown" is the honest value for it.

Revision ID: ec30c4fb4c81
Revises: 7b22819d074d
Create Date: 2026-09-16 09:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "ec30c4fb4c81"
down_revision: str | None = "7b22819d074d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "parsed_signal",
        sa.Column(
            "entry_type",
            sa.Enum(
                "market",
                "limit",
                "limit_then_market",
                name="signal_entry_type",
                native_enum=False,
                length=32,
            ),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("parsed_signal", "entry_type")
