"""bot dialog state

Where a Telegram conversation is, mid-dialog. aiogram's default storage is a
dictionary in memory; the plan ruled that out before the bot existed, because a
dialog that forgets where it was answers the next message as though it were the
answer to the previous question -- and a deploy is enough to make it forget.

The primary key is aiogram's whole ``StorageKey`` flattened into one string
rather than a composite of its parts. Two of those parts are nullable, and a
NULL in a composite key is not a value that can be matched, so the same
conversation would insert a fresh row on every message.

Not owner-scoped: the key arrives from Telegram before anything has resolved
who is speaking, and the bot answers exactly one user id anyway.

Revision ID: d1d0ff6ae9d1
Revises: b5c1e93a77d2
Create Date: 2026-08-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d1d0ff6ae9d1"
down_revision: str | None = "b5c1e93a77d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "bot_dialog_state",
        sa.Column("key", sa.String(length=200), nullable=False),
        sa.Column("bot_id", sa.BigInteger(), nullable=False),
        sa.Column("chat_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(length=128), nullable=True),
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("key", name=op.f("pk_bot_dialog_state")),
    )
    op.create_index(
        "ix_bot_dialog_state_chat_id_user_id",
        "bot_dialog_state",
        ["chat_id", "user_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_bot_dialog_state_chat_id_user_id", table_name="bot_dialog_state")
    op.drop_table("bot_dialog_state")
