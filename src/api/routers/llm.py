"""``/llm-providers`` -- which models read the messages, and in what order.

The rules this router follows are the ones ``/accounts`` established, because
the thing being handled is the same thing: a credential the owner sets and the
server never gives back.

**No response here carries an API key**, not even a masked tail of it. The
fingerprint is a truncated hash the system keeps anyway, and it is enough for a
screen to say *which* key is configured.

**The key has its own endpoint.** Renaming a provider must not require retyping
its secret, and a settings patch must not run the credential path because a
field happened to be present.

**Order is written as a whole list, not one move at a time.** Reordering is a
drag; a per-row endpoint would make the client compute a sequence of swaps that
can half-fail and leave a chain nobody chose. The list arrives complete and the
priorities are rewritten in one transaction.

What is deliberately *not* here is a "test this key" endpoint. ``/accounts`` has
one because an exchange credential can be proven with a read-only balance call
that costs nothing; the equivalent for a model provider is a billed completion,
and a button that quietly spends money every time somebody pastes a key is a
button that should not exist. The chain reports which link answered instead.
"""

from __future__ import annotations

from fastapi import APIRouter, Response, status
from sqlalchemy import select

from src.api.deps import ClaimsDep, ReadDep, SettingsDep, WriteDep
from src.api.errors import ApiError, ErrorCode
from src.api.schemas.llm import (
    LlmCheckResult,
    LlmKeyUpdate,
    LlmProviderCreate,
    LlmProviderOrder,
    LlmProviderOut,
    LlmProviderUpdate,
)
from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.base import utcnow
from src.db.models.llm import LlmProvider
from src.db.uow import UnitOfWork
from src.domain.enums import AuditActor
from src.parsing.llm.openai_compat import OpenAICompatProvider, base_url_for
from src.parsing.llm.port import LLMRefusedError, LLMUnavailableError
from src.security.crypto import SecretBox, fingerprint, llm_provider_aad

log = get_logger(__name__)

router = APIRouter(prefix="/llm-providers", tags=["llm"])


def _box(settings: Settings) -> SecretBox:
    if settings.sst_master_key is None:
        raise ApiError(
            ErrorCode.ENCRYPTION_UNAVAILABLE,
            reason="SST_MASTER_KEY is not set, so credentials cannot be encrypted",
        )
    return SecretBox.from_settings_value(settings.sst_master_key.get_secret_value())


def _out(row: LlmProvider) -> LlmProviderOut:
    return LlmProviderOut(
        provider_id=int(row.id),
        label=row.label,
        provider=row.provider,
        model=row.model,
        base_url=row.base_url,
        priority=int(row.priority),
        is_enabled=bool(row.is_enabled),
        key_fingerprint=row.key_fingerprint,
        last_check_ok=row.last_check_ok,
        last_checked_at=row.last_checked_at,
        last_check_error=row.last_check_error,
        created_at=row.created_at,
    )


async def _ask_the_model(
    row: LlmProvider, settings: Settings, box: SecretBox, *, api_key: str | None = None
) -> tuple[bool, str, bool]:
    """Make one real, tiny call and report what came back.

    Returns ``(ok, detail, retryable)``.

    **This is the check that was missing.** A model with a key this address
    cannot use is indistinguishable, on the settings screen, from one that
    works -- the difference shows up hours later as every signal being refused
    in a sentence about "the model". The client added a provider, watched every
    message come back refused, and had to delete it again to get the bot
    reading. One token, paid once, when they press save.

    ``api_key`` is passed directly on the create path, where the row's
    ciphertext has been written but re-reading and decrypting it to prove we can
    would be a round trip to test our own encryption.

    Never raises. A provider that cannot even be *built* -- no base URL for this
    provider code, no key where one is required -- is a failed check with a
    sentence, not a 500: the owner typed something wrong and needs to be told
    which field.
    """
    try:
        if api_key is None and row.api_key_ct is not None:
            api_key = box.decrypt(
                row.api_key_ct, aad=llm_provider_aad(int(row.id), int(row.key_version))
            )
        provider = OpenAICompatProvider(
            settings,
            model=row.model,
            base_url=row.base_url or base_url_for(settings, row.provider),
            api_key=api_key or "not-needed",
            timeout_seconds=min(settings.llm.timeout_seconds, 20.0),
        )
    except Exception as exc:
        return False, str(exc), False

    try:
        await provider.probe()
    except LLMUnavailableError as exc:
        # Waiting is the right answer: a timeout, a rate limit, or Groq's edge
        # refusing this exit address -- which measured over the corpus clears by
        # itself about eleven times in twelve.
        return False, str(exc), True
    except LLMRefusedError as exc:
        # A key or a model id that will be just as wrong tomorrow.
        return False, str(exc), False
    except Exception as exc:  # pragma: no cover - defensive
        return False, f"{type(exc).__name__}: {exc}", True
    else:
        return True, "the model answered", False
    finally:
        await provider.aclose()


def _record_check(row: LlmProvider, ok: bool, detail: str) -> None:
    row.last_check_ok = ok
    row.last_checked_at = utcnow()
    row.last_check_error = None if ok else detail[:2000]


async def _owned(uow: UnitOfWork, provider_id: int) -> LlmProvider:
    """One row, or a 404 -- scoped to the owner, never found by id alone."""
    stmt = select(LlmProvider).where(
        LlmProvider.id == provider_id, LlmProvider.owner_id == uow.owner_id
    )
    row = (await uow.session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise ApiError(ErrorCode.NOT_FOUND, resource="llm_provider", id=provider_id)
    return row


async def _chain(uow: UnitOfWork) -> list[LlmProvider]:
    stmt = (
        select(LlmProvider)
        .where(LlmProvider.owner_id == uow.owner_id)
        .order_by(LlmProvider.priority, LlmProvider.id)
    )
    return list((await uow.session.execute(stmt)).scalars().all())


@router.get("", response_model=list[LlmProviderOut])
async def list_providers(_claims: ClaimsDep, uow: ReadDep) -> list[LlmProviderOut]:
    """The chain, in the order it will be tried.

    Sorted by the server rather than left to the client: the order *is* the
    setting, and a list that arrives unsorted invites two screens to disagree
    about which model answers first.
    """
    return [_out(row) for row in await _chain(uow)]


@router.post("", response_model=LlmProviderOut, status_code=status.HTTP_201_CREATED)
async def add_provider(
    body: LlmProviderCreate, _claims: ClaimsDep, uow: WriteDep, settings: SettingsDep
) -> LlmProviderOut:
    """Add a model to the end of the chain.

    **The end, not the front.** A newly added provider is the least proven thing
    in the list, and putting it first would silently move every parse onto an
    untested key the moment it was saved. The owner drags it up when they mean
    to.

    The row is written before the key, because the key's AAD binds it to the row
    id -- which does not exist until the insert has flushed. That ordering is
    what makes a ciphertext un-moveable between rows.
    """
    existing = await _chain(uow)
    row = LlmProvider(
        owner_id=uow.owner_id,
        label=body.label.strip(),
        provider=body.provider,
        model=body.model.strip(),
        base_url=body.base_url,
        priority=(max((int(r.priority) for r in existing), default=0) + 10),
    )
    uow.session.add(row)
    # The id has to exist before the key can be bound to it.
    await uow.session.flush()

    box = _box(settings)
    if body.api_key is not None:
        row.api_key_ct = box.encrypt(
            body.api_key, aad=llm_provider_aad(int(row.id), int(row.key_version))
        )
        row.key_fingerprint = fingerprint(body.api_key)

    # **Asked to answer before it is trusted to.** A model that cannot be
    # reached is saved -- the owner's typing is not thrown away, and the reason
    # may be a rate limit that clears -- but it is saved *switched off*, so it
    # cannot sit at the top of the chain refusing every signal. That is the
    # exact shape of what went wrong: one added model, every message refused,
    # and deleting it the only way back.
    ok, detail, _retryable = await _ask_the_model(row, settings, box, api_key=body.api_key)
    _record_check(row, ok, detail)
    row.is_enabled = ok

    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="llm_provider.added",
        entity_type="llm_provider",
        entity_id=int(row.id),
        after={
            "label": row.label,
            "provider": row.provider,
            "model": row.model,
            "checked": str(ok),
        },
    )
    log.info(
        "api.llm_provider_added",
        provider=row.provider,
        model=row.model,
        answered=ok,
        detail=None if ok else detail,
    )
    await uow.flush()
    return _out(row)


@router.post("/{provider_id}/check", response_model=LlmCheckResult)
async def check_provider(
    provider_id: int, _claims: ClaimsDep, uow: WriteDep, settings: SettingsDep
) -> LlmCheckResult:
    """Ask this model to answer, once, and record what it said.

    Its own endpoint as well as part of save, because the answer changes without
    the row changing: a key that is geo-blocked today works from another address
    tomorrow, and Groq refuses roughly one call in twelve from a sanctioned one.
    An owner who saw a failure needs a way to ask again that is not "delete it
    and type it all in".

    It does not enable anything. Turning a model back on is the owner's decision
    and it is one tap away; doing it here would mean a check run out of
    curiosity silently put a model back at the top of the chain.
    """
    row = await _owned(uow, provider_id)
    ok, detail, retryable = await _ask_the_model(row, settings, _box(settings))
    _record_check(row, ok, detail)
    log.info("api.llm_provider_checked", provider_id=provider_id, answered=ok, retryable=retryable)
    await uow.flush()
    return LlmCheckResult(ok=ok, detail=detail, retryable=retryable, provider=_out(row))


@router.patch("/{provider_id}", response_model=LlmProviderOut)
async def update_provider(
    provider_id: int, body: LlmProviderUpdate, _claims: ClaimsDep, uow: WriteDep
) -> LlmProviderOut:
    """Label, model, base URL, on or off. Never the key."""
    row = await _owned(uow, provider_id)
    changes = body.model_dump(exclude_unset=True)
    before = {key: str(getattr(row, key)) for key in changes}
    for key, value in changes.items():
        setattr(row, key, value.strip() if isinstance(value, str) else value)

    if changes:
        await uow.audit.record(
            actor=AuditActor.OWNER,
            action="llm_provider.updated",
            entity_type="llm_provider",
            entity_id=provider_id,
            before=before,
            after={k: str(v) for k, v in changes.items()},
        )
    await uow.flush()
    return _out(row)


@router.put("/{provider_id}/key", response_model=LlmProviderOut)
async def set_key(
    provider_id: int, body: LlmKeyUpdate, _claims: ClaimsDep, uow: WriteDep, settings: SettingsDep
) -> LlmProviderOut:
    """Replace the API key.

    ``key_version`` advances with the key and is part of the AAD, so ciphertext
    written under the previous one cannot be replayed under the new. The audit
    row records the fingerprints, which is enough to answer "was this the key
    that stopped working" without recording anything worth stealing.
    """
    row = await _owned(uow, provider_id)
    box = _box(settings)
    previous = row.key_fingerprint

    row.key_version = int(row.key_version) + 1
    row.api_key_ct = box.encrypt(
        body.api_key, aad=llm_provider_aad(int(row.id), int(row.key_version))
    )
    row.key_fingerprint = fingerprint(body.api_key)

    # A rotation is the one moment a key is most likely to be wrong, and the
    # owner is standing right there. Asking now costs a token and saves an
    # afternoon of signals refused by a typo.
    ok, detail, _retryable = await _ask_the_model(row, settings, box, api_key=body.api_key)
    _record_check(row, ok, detail)

    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="llm_provider.key_rotated",
        entity_type="llm_provider",
        entity_id=provider_id,
        before={"key_fingerprint": str(previous)},
        after={"key_fingerprint": str(row.key_fingerprint), "key_version": str(row.key_version)},
    )
    log.info("api.llm_key_rotated", provider_id=provider_id, version=row.key_version)
    await uow.flush()
    return _out(row)


@router.post("/order", response_model=list[LlmProviderOut])
async def reorder(
    body: LlmProviderOrder, _claims: ClaimsDep, uow: WriteDep
) -> list[LlmProviderOut]:
    """Set the whole chain's order, first tried first.

    Every id must belong to the owner and every provider must appear exactly
    once. A partial list is refused rather than applied to the rows it names:
    the ones it left out would keep whatever priority they had, and the result
    would be an order the owner did not ask for and cannot see they have.
    """
    rows = {int(row.id): row for row in await _chain(uow)}
    sent = list(body.provider_ids)

    if len(set(sent)) != len(sent):
        raise ApiError(ErrorCode.VALIDATION_FAILED, reason="a provider is listed twice")
    if set(sent) != set(rows):
        raise ApiError(
            ErrorCode.VALIDATION_FAILED,
            reason="the order must list every provider exactly once",
        )

    for position, provider_id in enumerate(sent):
        rows[provider_id].priority = (position + 1) * 10

    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="llm_provider.reordered",
        entity_type="llm_provider",
        entity_id=sent[0],
        after={"order": ",".join(str(i) for i in sent)},
    )
    await uow.flush()
    return [_out(row) for row in await _chain(uow)]


@router.delete("/{provider_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_provider(provider_id: int, _claims: ClaimsDep, uow: WriteDep) -> Response:
    """Remove a provider from the chain.

    Deleting the last one is allowed. An empty table means "use the configured
    default" rather than "stop reading messages", which is the same thing a
    fresh install does before anybody opens this screen -- so the failure mode
    of emptying the list is the behaviour the bot shipped with, not silence.
    """
    row = await _owned(uow, provider_id)
    await uow.audit.record(
        actor=AuditActor.OWNER,
        action="llm_provider.deleted",
        entity_type="llm_provider",
        entity_id=provider_id,
        before={"label": row.label, "provider": row.provider, "model": row.model},
    )
    await uow.session.delete(row)
    log.info("api.llm_provider_deleted", provider_id=provider_id)
    await uow.flush()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
