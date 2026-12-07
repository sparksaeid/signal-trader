"""``/meta`` -- the vocabulary and the venue list.

Static for the lifetime of the process: the tables are Python literals, so the
catalogue is built once at import and every request after that is a dictionary
lookup and an ``ETag`` comparison. A client that already has it gets a 304 and
nothing else, which matters because this is the first request the Mini App makes
and the one every screen waits on.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from decimal import Decimal
from enum import Enum

from fastapi import APIRouter, Request, Response, status

from src.api.schemas.meta import (
    EnumCatalogue,
    EnumValue,
    RiskTemplate,
    RiskTemplateList,
    Venue,
    VenueField,
    VenueList,
)
from src.domain import deny
from src.domain.enums import Language
from src.domain.templates import TEMPLATES
from src.exchanges.registry import VENUES
from src.notifications import labels
from src.parsing import reasons
from src.trading.routing import DENIAL_LABELS

router = APIRouter(tags=["meta"])

#: Name on the wire -> the table it comes from. Snake_case because that is what
#: the rest of this API speaks; the client indexes by these strings.
#:
#: Deliberately hand-written rather than derived from ``labels.__all__``: this
#: list is the *contract*, and it should change when somebody decides it does,
#: not because a table was added for the bot's own use.
_TABLES: dict[str, labels.Table] = {
    "side": labels.SIDE,
    "trade_status": labels.TRADE_STATUS,
    "trade_mode": labels.TRADE_MODE,
    "exit_reason": labels.EXIT_REASON,
    "bracket_mode": labels.BRACKET_MODE,
    "order_status": labels.ORDER_STATUS,
    "order_type": labels.ORDER_TYPE,
    "order_purpose": labels.ORDER_PURPOSE,
    "leg_kind": labels.LEG_KIND,
    "leg_status": labels.LEG_STATUS,
    "signal_type": labels.SIGNAL_TYPE,
    "parser_kind": labels.PARSER_KIND,
    "target_kind": labels.TARGET_KIND,
    "raw_message_status": labels.RAW_MESSAGE_STATUS,
    "channel_kind": labels.CHANNEL_KIND,
    "channel_mode": labels.CHANNEL_MODE,
    "environment": labels.ENVIRONMENT,
    "exchange": labels.EXCHANGE,
    "margin_mode": labels.MARGIN_MODE,
    "position_mode": labels.POSITION_MODE,
    "health": labels.HEALTH,
    "breaker": labels.BREAKER,
    "risk_mode": labels.RISK_MODE,
    "leverage_mode": labels.LEVERAGE_MODE,
    "entry_mode": labels.ENTRY_MODE,
    "entry_order_type": labels.ENTRY_ORDER_TYPE,
    "on_insufficient_margin": labels.ON_INSUFFICIENT_MARGIN,
    "on_edit": labels.ON_EDIT,
    "on_unprotected": labels.ON_UNPROTECTED,
    "side_filter": labels.SIDE_FILTER,
    "notification_kind": labels.TITLE,
    "audit_actor": labels.AUDIT_ACTOR,
    "language": labels.LANGUAGE,
}


def _values(table: labels.Table, *, icons: bool = False) -> tuple[EnumValue, ...]:
    return tuple(
        EnumValue(
            value=key,
            fa=words.get(Language.FA, key),
            en=words.get(Language.EN, key),
            icon=labels.ICON.get(key) if icons else None,
        )
        for key, words in table.items()
    )


def _deny_values() -> tuple[EnumValue, ...]:
    """The refusals, from their own module.

    Kept separate from :data:`_TABLES` because ``deny.LABELS`` is keyed by the
    enum member rather than by its string, and because these codes are the ones
    the owner will read most often -- "why didn't it trade" is the question this
    whole catalogue exists to answer in one tap.
    """
    return tuple(
        EnumValue(
            value=code.value,
            fa=words.get(Language.FA, code.value),
            en=words.get(Language.EN, code.value),
        )
        for code, words in deny.LABELS.items()
    )


def _reject_values() -> tuple[EnumValue, ...]:
    """Why a message never became a signal, with its half of the enum attached.

    ``group`` is the part that earns its place: ``bot`` means nothing was read,
    so the owner's message is not what needs fixing. Deciding that here rather
    than in the client is the same rule the rest of this module follows -- the
    words live in Python, and so does which side of the line they fall on.
    """
    return tuple(
        EnumValue(
            value=code.value,
            fa=words.get(Language.FA, code.value),
            en=words.get(Language.EN, code.value),
            group="bot" if code in reasons.OURS else "message",
        )
        for code, words in reasons.LABELS.items()
    )


def _build_catalogue() -> EnumCatalogue:
    enums: dict[str, tuple[EnumValue, ...]] = {
        name: _values(table, icons=name == "notification_kind") for name, table in _TABLES.items()
    }
    enums["deny_code"] = _deny_values()
    # Why a signal reached no account at all -- a different question from why a
    # trade was refused, and the one the signals screen could not answer.
    enums["route_denial"] = tuple(
        EnumValue(value=code, fa=fa, en=en) for code, (fa, en) in DENIAL_LABELS.items()
    )
    # Why there was no signal at all. The third and last of the three "why
    # didn't it trade" vocabularies, and the one that was missing: a message the
    # model never read produced a card with no numbers on it, and the chart --
    # the only thing on that card with an opinion -- reported invalid geometry.
    enums["reject_code"] = _reject_values()
    # Epoch rather than "now": the content is fixed at import, and a timestamp
    # that moved every restart would break the ETag for no reason.
    return EnumCatalogue(generated_at=dt.datetime(1970, 1, 1, tzinfo=dt.UTC), enums=enums)


def _build_venues() -> VenueList:
    return VenueList(
        venues=tuple(
            Venue(
                code=profile.code.value,
                fa=labels.label(labels.EXCHANGE, profile.code, Language.FA),
                en=labels.label(labels.EXCHANGE, profile.code, Language.EN),
                credential_fields=tuple(
                    VenueField(name=field) for field in profile.credential_fields
                ),
                environments=tuple(env.value for env in profile.environments),
                shared_credential=profile.shared_credential,
            )
            for profile in VENUES.values()
        )
    )


def _gate_value(value: object) -> object:
    """One template gate, in the spelling ``PATCH /risk-profiles`` accepts.

    Encoded here rather than left to Pydantic's ``object`` serializer, because
    the whole point of this payload is that the client can post it back
    unexamined: a ``Decimal`` that went out as a JSON float would come back as a
    float, and ``0.5`` is not the only number a template holds.
    """
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        # The project's money rule, and it applies to a percentage for the same
        # reason: a string is the only encoding that survives the round trip.
        return format(value.normalize(), "f")
    return value


def _build_templates() -> RiskTemplateList:
    return RiskTemplateList(
        templates=tuple(
            RiskTemplate(
                code=template.code,
                fa=template.fa,
                en=template.en,
                fa_note=template.fa_note,
                en_note=template.en_note,
                venue=template.venue,
                gates={key: _gate_value(value) for key, value in template.gates.items()},
            )
            for template in TEMPLATES
        )
    )


def _etag(payload: object) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return '"' + hashlib.sha256(body.encode()).hexdigest()[:32] + '"'


# Built once, at import. Both are pure data over Python literals -- no I/O, no
# event loop, nothing that could block a request.
CATALOGUE = _build_catalogue()
_CATALOGUE_BODY = CATALOGUE.model_dump(mode="json")
_CATALOGUE_ETAG = _etag(_CATALOGUE_BODY)

VENUE_LIST = _build_venues()
_VENUES_BODY = VENUE_LIST.model_dump(mode="json")
_VENUES_ETAG = _etag(_VENUES_BODY)

TEMPLATE_LIST = _build_templates()
_TEMPLATES_BODY = TEMPLATE_LIST.model_dump(mode="json")
_TEMPLATES_ETAG = _etag(_TEMPLATES_BODY)

#: Cache it, but ask every time -- which is what ``no-cache`` actually means.
#:
#: This said ``max-age=86400`` under a comment claiming the ``ETag`` would catch
#: a redeploy "within one request either way". It does not, and the difference
#: is a day of the owner reading machine names.
#:
#: A fresh ``max-age`` response is *not revalidated*: the browser serves it from
#: disk without asking, so the ``ETag`` is never compared and the server never
#: gets the chance to say it changed. The rest of the app survives a deploy
#: because ``index.html`` is ``no-store`` and every asset filename carries a new
#: hash -- but this URL never changes, so a client that fetched the catalogue an
#: hour before a deploy keeps the old vocabulary for the next twenty-three.
#:
#: That is exactly how it failed: the server was serving ``reject_code`` and the
#: page, on a hard reload, was still rendering ``llm_unavailable`` as itself.
#:
#: ``no-cache`` keeps the copy and revalidates it, so the steady state is one
#: conditional request per launch answered with a 304 and no body -- a few
#: hundred bytes for a vocabulary that is always the server's.
_CACHE_CONTROL = "private, no-cache"


def _conditional(request: Request, response: Response, etag: str) -> bool:
    """Set the caching headers; report whether the client already has it."""
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = _CACHE_CONTROL
    return etag in {
        candidate.strip() for candidate in request.headers.get("if-none-match", "").split(",")
    }


@router.get("/meta/enums", response_model=EnumCatalogue)
async def enums(request: Request, response: Response) -> object:
    if _conditional(request, response, _CATALOGUE_ETAG):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=dict(response.headers))
    return _CATALOGUE_BODY


@router.get("/meta/venues", response_model=VenueList)
async def venues(request: Request, response: Response) -> object:
    if _conditional(request, response, _VENUES_ETAG):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=dict(response.headers))
    return _VENUES_BODY


@router.get("/meta/risk-templates", response_model=RiskTemplateList)
async def risk_templates(request: Request, response: Response) -> object:
    """The starter postures, for a button that fills the gates form.

    **These used to be two rows in the database, and that was the wrong shape.**
    The seed wrote «محافظه‌کارانه» and «تهاجمی» as two profiles while the Mini App
    edits exactly one of them -- ``profiles.find(is_default)`` -- so the
    aggressive row was an orphan nobody could see or choose, and the *name*
    stopped describing the rules the moment a gate was edited, leaving a profile
    called "conservative" running at 5% risk.

    A template is not a mode. Nothing here is ever written by itself: the client
    puts these values into the form, the owner edits whatever they like, and the
    save is the ordinary ``PATCH`` it always was.
    """
    if _conditional(request, response, _TEMPLATES_ETAG):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=dict(response.headers))
    return _TEMPLATES_BODY


__all__ = ["CATALOGUE", "TEMPLATE_LIST", "VENUE_LIST", "router"]
