"""The models that read the messages, and the order they are tried in.

**This was configuration and it should not have been.** The provider, the model
name and both fallbacks lived in ``LLMSettings`` -- environment variables, fixed
at startup, editable only by whoever has the box. The client changes every other
credential in this system from the Mini App; a model key was the one thing that
still needed SSH, and the one most likely to need changing in a hurry.

The reason it is likely is in ``LLMSettings``' own docstring: Groq refuses about
one call in twelve from a sanctioned address at the network edge, and Google
geo-checks the API key rather than the connection, so a proxy does not reliably
fix Gemini either. Which provider answers is a question that changes with the
weather, and answering it used to mean an edit and a restart.

So: rows, in an order the owner sets. The chain is tried top down, and anything
disabled is skipped without being forgotten. The key is encrypted exactly as an
exchange secret is -- same box, same AAD discipline, a separate prefix so a
ciphertext cannot be moved between the two tables -- and no endpoint ever returns
it. The fingerprint is what the screen shows instead.

Falling back to :class:`~src.config.settings.LLMSettings` when the table is empty
is deliberate and not a transitional shim: a fresh install parses messages before
anybody has opened the settings screen, and an owner who deletes every row should
get the configured default rather than a bot that has quietly stopped reading.
"""

from __future__ import annotations

import datetime as dt

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base, IdMixin, OwnerScopedMixin, TimestampMixin
from src.db.types import Label


class LlmProvider(Base, IdMixin, OwnerScopedMixin, TimestampMixin):
    """One model the parser may call, and where it sits in the chain."""

    __tablename__ = "llm_provider"
    __table_args__ = (
        # Two rows for the same provider *and* model would be two names for one
        # thing, and the owner could not tell them apart in a list.
        UniqueConstraint("owner_id", "provider", "model", name="uq_llm_provider_owner_model"),
        CheckConstraint("priority >= 0", name="ck_llm_provider_priority_non_negative"),
    )

    #: What the owner calls it. The provider and model are shown too, but a
    #: label is what makes two OpenAI-compatible endpoints distinguishable.
    label: Mapped[str] = mapped_column(Label, nullable=False)

    #: Which client implementation speaks to it. Deliberately a plain string
    #: against the same set ``LLMSettings.provider`` accepts, rather than a new
    #: database enum: adding a provider should not be a migration.
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(128), nullable=False)

    #: For ``openai_compat`` and ``ollama``, which are only a base URL apart.
    base_url: Mapped[str | None] = mapped_column(String(256))

    # ----------------------------------------------------------- credentials
    #: Encrypted under the master key, with the row and key version bound in as
    #: AAD. Nullable because a local Ollama needs no key.
    api_key_ct: Mapped[bytes | None] = mapped_column(LargeBinary)
    key_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1")
    )
    #: Truncated SHA-256, so the screen can say *which* key is set without the
    #: server ever having to send one back.
    key_fingerprint: Mapped[str | None] = mapped_column(String(32))

    # ----------------------------------------------------------------- order
    #: Lower is tried first. Not unique on purpose: reordering a list by
    #: rewriting every row's priority inside one transaction would trip a unique
    #: constraint halfway through unless the writes were carefully sequenced,
    #: and ties broken by id are harmless.
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, default=100, server_default=text("100")
    )
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )

    # ------------------------------------------------------------- last check
    #: What happened the last time this model was actually asked to answer.
    #:
    #: A key that does not work looks exactly like one that does, from a
    #: settings screen -- and the difference surfaces hours later as every
    #: signal being refused. So adding a model, rotating its key and pressing
    #: "test" all make one real one-token call, and the answer is kept here.
    #: ``None`` means never checked, which is what an existing row becomes on
    #: upgrade: not a failure, and not a tick either.
    last_check_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_checked_at: Mapped[dt.datetime | None] = mapped_column(DateTime(timezone=True))
    #: The provider's own sentence when it refused. "model not found" and
    #: "invalid api key" send the owner to two different fields, and only the
    #: provider knows which it was.
    last_check_error: Mapped[str | None] = mapped_column(Text)


__all__ = ["LlmProvider"]
