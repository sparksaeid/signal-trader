"""One error envelope, one vocabulary, both languages.

Every non-2xx response this API produces has the same four-key shape:

.. code-block:: json

    {"code": "kill_switch_engaged",
     "message": "کلید توقف اضطراری فعال است",
     "detail": {"engaged_by": "owner"},
     "correlation_id": "9f2c…"}

The reasoning is the same as :mod:`src.domain.deny`, which this deliberately
mirrors. ``code`` is **stable** and is what the client switches on -- renaming
one is a breaking change, not a refactor. ``message`` is **already localised**,
because the labels live in Python (``deny.LABELS``, ``notifications.labels``) and
copying that table into TypeScript is how the two come to disagree; the client
renders what it is given. ``detail`` carries the numbers, so a message can say
which limit was hit rather than that one was. ``correlation_id`` is on every
error including the 500s, so the owner can send a screenshot and the log line is
one grep away.

**A 500 never carries its exception text.** The traceback goes to the log with
the correlation id; the client gets a generic sentence and that id. An internal
error message reaching a webview is how a connection string ends up in a
screenshot.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src.api.middleware import HEADER as CORRELATION_HEADER
from src.api.middleware import correlation_of
from src.config.logging import get_logger
from src.domain.enums import Language
from src.observability.logging_ctx import correlation_id as correlation_ctx

log = get_logger(__name__)


class ErrorCode(StrEnum):
    """Every way this API says no.

    Grouped by who has to do something about it: the caller, the owner, or us.
    """

    # -- the caller sent something wrong -----------------------------------
    VALIDATION_FAILED = "validation_failed"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    IDEMPOTENCY_MISMATCH = "idempotency_mismatch"
    UNSUPPORTED = "unsupported"

    # -- the caller is not allowed -----------------------------------------
    UNAUTHENTICATED = "unauthenticated"
    INVALID_INIT_DATA = "invalid_init_data"
    TOKEN_EXPIRED = "token_expired"  # noqa: S105 - an error code, not a credential
    NOT_THE_OWNER = "not_the_owner"
    FORBIDDEN = "forbidden"
    RATE_LIMITED = "rate_limited"
    SUBSCRIPTION_REQUIRED = "subscription_required"
    PLAN_LIMIT_REACHED = "plan_limit_reached"

    # -- the system is refusing on purpose ---------------------------------
    KILL_SWITCH_ENGAGED = "kill_switch_engaged"
    TRADING_DISABLED = "trading_disabled"
    SOFT_PAUSED = "soft_paused"
    ACCOUNT_DISABLED = "account_disabled"
    #: The request was fine; the trade was refused by a gate. ``detail.deny_code``
    #: carries the :class:`~src.domain.deny.DenyCode`, which has its own labels.
    DENIED = "denied"

    # -- something outside us failed ---------------------------------------
    EXCHANGE_ERROR = "exchange_error"
    EXCHANGE_UNREACHABLE = "exchange_unreachable"
    TELEGRAM_ERROR = "telegram_error"
    CREDENTIALS_REJECTED = "credentials_rejected"

    # -- ours --------------------------------------------------------------
    #: The server has no master key, so no credential can be encrypted or read.
    #:
    #: Its own code rather than an internal error, because it is a *deployment*
    #: state with an owner-visible cause: the box is running without
    #: ``SST_MASTER_KEY``. As an internal error it reached the Mini App as "an
    #: unexpected error occurred" and a correlation id, which is the right
    #: answer for a traceback and the wrong one for a missing setting -- the
    #: owner taps Save on a model key, sees that, and has no reason to suspect
    #: the environment file.
    ENCRYPTION_UNAVAILABLE = "encryption_unavailable"
    INTERNAL_ERROR = "internal_error"


def _t(fa: str, en: str) -> dict[Language, str]:
    return {Language.FA: fa, Language.EN: en}


#: Persian first, because the owner reads Persian. Exhaustive by test:
#: ``tests/unit/test_api_errors.py`` walks :class:`ErrorCode` and fails the build
#: on a code without both sentences -- the same guard the deny codes have.
MESSAGES: dict[ErrorCode, dict[Language, str]] = {
    ErrorCode.VALIDATION_FAILED: _t("اطلاعات ارسالی معتبر نیست", "The request body is not valid"),
    ErrorCode.NOT_FOUND: _t("پیدا نشد", "Not found"),
    ErrorCode.CONFLICT: _t(
        "این عملیات با وضعیت فعلی سازگار نیست", "This conflicts with the current state"
    ),
    ErrorCode.IDEMPOTENCY_MISMATCH: _t(
        "همین کلید قبلاً با درخواست دیگری استفاده شده است",
        "This idempotency key was already used with a different request",
    ),
    ErrorCode.UNSUPPORTED: _t(
        "این صرافی از این قابلیت پشتیبانی نمی‌کند",
        "This venue does not support that",
    ),
    ErrorCode.UNAUTHENTICATED: _t("وارد نشده‌اید", "Not signed in"),
    ErrorCode.INVALID_INIT_DATA: _t(
        "احراز هویت تلگرام معتبر نیست", "The Telegram sign-in data is not valid"
    ),
    ErrorCode.TOKEN_EXPIRED: _t("نشست منقضی شده است", "The session has expired"),
    ErrorCode.NOT_THE_OWNER: _t("این حساب مالک سیستم نیست", "This account is not the owner"),
    ErrorCode.FORBIDDEN: _t("این عملیات برای شما مجاز نیست", "You are not allowed to do that"),
    ErrorCode.RATE_LIMITED: _t("تعداد درخواست‌ها بیش از حد مجاز است", "Too many requests"),
    ErrorCode.SUBSCRIPTION_REQUIRED: _t(
        "اشتراک شما فعال نیست", "Your subscription is not active"
    ),
    ErrorCode.PLAN_LIMIT_REACHED: _t(
        "به سقف پلن خود رسیده‌اید", "You have reached your plan limit"
    ),
    ErrorCode.KILL_SWITCH_ENGAGED: _t("کلید توقف اضطراری فعال است", "The kill switch is engaged"),
    ErrorCode.TRADING_DISABLED: _t(
        "معامله در تنظیمات سیستم خاموش است", "Trading is switched off in system settings"
    ),
    ErrorCode.SOFT_PAUSED: _t("سیستم موقتاً متوقف است", "Trading is temporarily paused"),
    ErrorCode.ACCOUNT_DISABLED: _t("این حساب غیرفعال است", "This account is disabled"),
    ErrorCode.DENIED: _t("این معامله رد شد", "The trade was denied"),
    ErrorCode.EXCHANGE_ERROR: _t("صرافی خطا داد", "The exchange returned an error"),
    ErrorCode.EXCHANGE_UNREACHABLE: _t(
        "ارتباط با صرافی برقرار نشد", "The exchange could not be reached"
    ),
    ErrorCode.TELEGRAM_ERROR: _t("تلگرام خطا داد", "Telegram returned an error"),
    ErrorCode.CREDENTIALS_REJECTED: _t(
        "صرافی این کلید را نپذیرفت", "The exchange rejected these credentials"
    ),
    ErrorCode.ENCRYPTION_UNAVAILABLE: _t(
        "کلید رمزنگاری روی سرور تنظیم نشده، پس کلیدها ذخیره نمی‌شوند. "
        "مقدار SST_MASTER_KEY را در فایل تنظیمات سرور بگذارید و سرویس را دوباره اجرا کنید.",
        "The server has no master key, so credentials cannot be stored. "
        "Set SST_MASTER_KEY in the server's environment and restart the service.",
    ),
    ErrorCode.INTERNAL_ERROR: _t(
        "خطای داخلی سرور. این شناسه را برای پیگیری بفرستید.",
        "Internal server error. Send this id for tracing.",
    ),
}

#: The HTTP status each code answers with. Kept next to the codes rather than at
#: every raise site, so one code cannot be a 400 here and a 409 there.
STATUSES: dict[ErrorCode, int] = {
    ErrorCode.VALIDATION_FAILED: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.NOT_FOUND: status.HTTP_404_NOT_FOUND,
    ErrorCode.CONFLICT: status.HTTP_409_CONFLICT,
    ErrorCode.IDEMPOTENCY_MISMATCH: status.HTTP_409_CONFLICT,
    ErrorCode.UNSUPPORTED: status.HTTP_400_BAD_REQUEST,
    ErrorCode.UNAUTHENTICATED: status.HTTP_401_UNAUTHORIZED,
    ErrorCode.INVALID_INIT_DATA: status.HTTP_401_UNAUTHORIZED,
    ErrorCode.TOKEN_EXPIRED: status.HTTP_401_UNAUTHORIZED,
    ErrorCode.NOT_THE_OWNER: status.HTTP_403_FORBIDDEN,
    ErrorCode.FORBIDDEN: status.HTTP_403_FORBIDDEN,
    ErrorCode.SUBSCRIPTION_REQUIRED: status.HTTP_403_FORBIDDEN,
    ErrorCode.PLAN_LIMIT_REACHED: status.HTTP_409_CONFLICT,
    ErrorCode.RATE_LIMITED: status.HTTP_429_TOO_MANY_REQUESTS,
    ErrorCode.KILL_SWITCH_ENGAGED: status.HTTP_409_CONFLICT,
    ErrorCode.TRADING_DISABLED: status.HTTP_409_CONFLICT,
    ErrorCode.SOFT_PAUSED: status.HTTP_409_CONFLICT,
    ErrorCode.ACCOUNT_DISABLED: status.HTTP_409_CONFLICT,
    ErrorCode.DENIED: status.HTTP_422_UNPROCESSABLE_CONTENT,
    ErrorCode.EXCHANGE_ERROR: status.HTTP_502_BAD_GATEWAY,
    ErrorCode.EXCHANGE_UNREACHABLE: status.HTTP_504_GATEWAY_TIMEOUT,
    ErrorCode.TELEGRAM_ERROR: status.HTTP_502_BAD_GATEWAY,
    ErrorCode.CREDENTIALS_REJECTED: status.HTTP_400_BAD_REQUEST,
    ErrorCode.ENCRYPTION_UNAVAILABLE: status.HTTP_503_SERVICE_UNAVAILABLE,
    ErrorCode.INTERNAL_ERROR: status.HTTP_500_INTERNAL_SERVER_ERROR,
}


def message_for(code: ErrorCode, language: Language = Language.FA) -> str:
    """The sentence for a code, falling back to the code itself."""
    return MESSAGES.get(code, {}).get(language, code.value)


class ApiError(Exception):
    """The only exception a router should raise deliberately.

    ``detail`` is JSON-shaped because it is rendered: the limit that was hit, the
    field that was wrong, the deny code underneath. A message that says which
    number was exceeded is actionable; one that says a limit was exceeded is not.
    """

    def __init__(
        self,
        code: ErrorCode,
        *,
        status_code: int | None = None,
        headers: dict[str, str] | None = None,
        messages: dict[Language, str] | None = None,
        **detail: Any,
    ) -> None:
        self.code = code
        #: A sentence more specific than the code's own, in both languages.
        #:
        #: ``CONFLICT`` says "this conflicts with the current state", which is
        #: true of every refusal and tells the owner nothing about *this* one --
        #: "the price is below your entry, so a stop there would close the
        #: position now" and "nothing has filled yet" send them to different
        #: places. The handler picks the owner's language.
        self.messages = messages
        self.status_code = status_code or STATUSES.get(code, 400)
        #: Headers the refusal itself carries. ``Retry-After`` is the one that
        #: matters: a 429 without it is a 429 the client hammers against, because
        #: nothing told it how long to wait. Setting the header on the injected
        #: ``Response`` does not work -- raising discards that object and the
        #: handler builds a new one -- so it has to travel with the exception.
        self.headers = headers or {}
        self.detail = detail
        super().__init__(code.value)


def language_of(request: Request) -> Language:
    """Which language to answer in.

    The owner's stored preference is attached to the request by the auth
    dependency once it exists; before that -- and for the errors raised *by* auth
    -- ``Accept-Language`` is the only signal available. Persian is the default
    because the owner reads Persian.
    """
    stored = getattr(request.state, "language", None)
    if isinstance(stored, Language):
        return stored
    header = request.headers.get("accept-language", "")
    return Language.EN if header.strip().lower().startswith("en") else Language.FA


def envelope(
    code: ErrorCode,
    *,
    language: Language = Language.FA,
    detail: dict[str, Any] | None = None,
    message: str | None = None,
    correlation: str | None = None,
) -> dict[str, Any]:
    """The body of every error response."""
    return {
        "code": code.value,
        "message": message or message_for(code, language),
        "detail": detail or {},
        "correlation_id": correlation or correlation_ctx.get(),
    }


def _response(
    code: ErrorCode,
    *,
    request: Request,
    detail: dict[str, Any] | None = None,
    status_code: int | None = None,
    headers: dict[str, str] | None = None,
    messages: dict[Language, str] | None = None,
) -> JSONResponse:
    """Build the envelope, and put the id in the header as well as the body.

    The header matters for the 500 path: that response is produced *outside* the
    correlation middleware, so nothing else would attach it -- and the id is the
    only actionable thing a 500 carries.
    """
    correlation = correlation_of(request)
    language = language_of(request)
    return JSONResponse(
        envelope(
            code,
            language=language,
            detail=detail,
            correlation=correlation,
            message=(messages or {}).get(language),
        ),
        status_code=status_code or STATUSES.get(code, 400),
        headers={CORRELATION_HEADER: correlation or "", **(headers or {})},
    )


#: Status codes a bare ``HTTPException`` maps onto. Anything unlisted becomes an
#: internal error, because an unmapped status means somebody raised a raw
#: ``HTTPException`` and that is the thing this module exists to replace.
_HTTP_TO_CODE: dict[int, ErrorCode] = {
    400: ErrorCode.VALIDATION_FAILED,
    401: ErrorCode.UNAUTHENTICATED,
    403: ErrorCode.NOT_THE_OWNER,
    404: ErrorCode.NOT_FOUND,
    # A wrong method is a request for something that is not there. It was
    # `UNSUPPORTED`, whose sentence is "this exchange does not support that" --
    # read out for a URL typo, which sends somebody looking at the venue.
    405: ErrorCode.NOT_FOUND,
    409: ErrorCode.CONFLICT,
    422: ErrorCode.VALIDATION_FAILED,
    429: ErrorCode.RATE_LIMITED,
}


#: Pydantic prefixes every location with where it came from. The client already
#: knows -- it sent the request -- and "body.leverage" is a worse label on a form
#: field than "leverage".
_LOCATIONS = frozenset({"body", "path", "query", "header", "cookie"})


def _field_path(loc: object) -> str:
    parts = [str(part) for part in loc] if isinstance(loc, (list, tuple)) else []
    if parts and parts[0] in _LOCATIONS:
        parts = parts[1:]
    return ".".join(parts)


def install(app: FastAPI) -> None:
    """Attach the handlers. Called once, by :func:`src.api.app.create_app`."""

    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        log.info(
            "api.refused",
            code=exc.code.value,
            path=request.url.path,
            status=exc.status_code,
            **exc.detail,
        )
        return _response(
            exc.code,
            request=request,
            detail=exc.detail,
            status_code=exc.status_code,
            headers=exc.headers,
            messages=exc.messages,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Pydantic's own error list, reduced to what a form can act on: which
        # field, and why. The raw list carries the input value, which for this
        # API can be an API secret.
        fields = [
            {"field": _field_path(error.get("loc", ())), "reason": error.get("msg", "")}
            for error in exc.errors()
        ]
        log.info("api.invalid", path=request.url.path, fields=fields)
        return _response(ErrorCode.VALIDATION_FAILED, request=request, detail={"fields": fields})

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_TO_CODE.get(exc.status_code, ErrorCode.INTERNAL_ERROR)
        detail: dict[str, Any] = {}
        # Only for statuses the caller can act on. A 5xx's detail is ours, and
        # ours is the text that must not reach a webview.
        if exc.status_code < 500 and isinstance(exc.detail, str) and exc.detail:
            detail["reason"] = exc.detail
        return _response(code, request=request, detail=detail, status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # exc_info, not str(exc): the text of an unexpected exception is the one
        # thing that must not reach a webview.
        log.exception("api.unhandled", path=request.url.path, error=type(exc).__name__)
        return _response(ErrorCode.INTERNAL_ERROR, request=request)


__all__ = [
    "MESSAGES",
    "STATUSES",
    "ApiError",
    "ErrorCode",
    "envelope",
    "install",
    "language_of",
    "message_for",
]
