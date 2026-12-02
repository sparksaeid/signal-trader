"""The error envelope: one shape, one vocabulary, and no leaks.

Two failures are being prevented here. The first is the small embarrassing one
the deny codes already guard against -- a new error code ships without its
Persian sentence, and the owner's screen says ``exchange_unreachable``. The
second is not small: an unhandled exception's text reaching a webview, which is
how a connection string ends up in a screenshot.
"""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import errors, middleware
from src.api.errors import ApiError, ErrorCode
from src.domain.enums import Language

pytestmark = pytest.mark.unit


@pytest.fixture
def client() -> TestClient:
    """A minimal app carrying only the handlers under test."""
    app = FastAPI()
    middleware.install(app)
    errors.install(app)

    @app.get("/deliberate")
    async def deliberate() -> None:
        raise ApiError(ErrorCode.KILL_SWITCH_ENGAGED, engaged_by="owner")

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("postgresql://sst:hunter2@localhost/sst")

    @app.get("/typed/{count}")
    async def typed(count: int) -> dict[str, int]:
        return {"count": count}

    return TestClient(app, raise_server_exceptions=False)


# ---------------------------------------------------------------------------
# The catalogue
# ---------------------------------------------------------------------------


def test_every_code_has_a_sentence_in_both_languages() -> None:
    for code in ErrorCode:
        sentences = errors.MESSAGES.get(code, {})
        for language in Language:
            assert sentences.get(language), f"{code.value} has no {language.value} message"


def test_every_code_has_exactly_one_status() -> None:
    """One code cannot be a 400 here and a 409 there."""
    for code in ErrorCode:
        assert code in errors.STATUSES, f"{code.value} has no HTTP status"
        assert 400 <= errors.STATUSES[code] <= 599


def test_the_two_languages_are_actually_different_text() -> None:
    """Catches a placeholder that was copied and never translated."""
    for code, sentences in errors.MESSAGES.items():
        if code is ErrorCode.INTERNAL_ERROR:
            continue
        assert sentences[Language.FA] != sentences[Language.EN], code.value


# ---------------------------------------------------------------------------
# The envelope
# ---------------------------------------------------------------------------


def test_a_deliberate_refusal_carries_code_message_detail_and_id(client: TestClient) -> None:
    response = client.get("/deliberate")

    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "kill_switch_engaged"
    assert body["message"] == errors.MESSAGES[ErrorCode.KILL_SWITCH_ENGAGED][Language.FA]
    assert body["detail"] == {"engaged_by": "owner"}
    assert body["correlation_id"]


def test_the_message_follows_accept_language(client: TestClient) -> None:
    body = client.get("/deliberate", headers={"Accept-Language": "en-GB,en"}).json()
    assert body["message"] == errors.MESSAGES[ErrorCode.KILL_SWITCH_ENGAGED][Language.EN]


def test_persian_is_the_default_when_nothing_is_asked_for(client: TestClient) -> None:
    body = client.get("/deliberate").json()
    assert body["message"] == errors.MESSAGES[ErrorCode.KILL_SWITCH_ENGAGED][Language.FA]


def test_the_correlation_id_is_echoed_in_the_header_and_the_body(client: TestClient) -> None:
    """The owner sends one screenshot; the log line has to be one grep away."""
    response = client.get("/deliberate")
    assert response.headers[middleware.HEADER] == response.json()["correlation_id"]


def test_a_client_supplied_correlation_id_is_honoured(client: TestClient) -> None:
    """One tap fanning out into three requests should be one thread in the log."""
    offered = "0123456789abcdef"
    body = client.get("/deliberate", headers={middleware.HEADER: offered}).json()
    assert body["correlation_id"] == offered


def test_a_hostile_correlation_id_is_replaced_not_logged(client: TestClient) -> None:
    """It is written into log files, so it does not get to be arbitrary text."""
    body = client.get("/deliberate", headers={middleware.HEADER: "'; DROP TABLE trade;--"}).json()
    assert body["correlation_id"] != "'; DROP TABLE trade;--"
    assert body["correlation_id"]


# ---------------------------------------------------------------------------
# The one that matters
# ---------------------------------------------------------------------------


def test_an_unhandled_exception_never_leaks_its_text(client: TestClient) -> None:
    response = client.get("/boom")

    assert response.status_code == 500
    body = response.json()
    assert body["code"] == "internal_error"
    assert "postgresql" not in response.text
    assert "hunter2" not in response.text
    # The id is the whole point: without it a 500 is unactionable.
    assert body["correlation_id"]


def test_a_validation_failure_names_the_field_but_not_the_value(client: TestClient) -> None:
    """The rejected value can be an API secret."""
    response = client.get("/typed/not-a-number")

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "validation_failed"
    assert body["detail"]["fields"][0]["field"] == "count"
    assert "not-a-number" not in response.text


def test_an_unrouted_path_still_gets_the_envelope(client: TestClient) -> None:
    """Starlette's own 404 would otherwise answer with a different shape."""
    body = client.get("/nowhere").json()
    assert body["code"] == "not_found"
    assert set(body) == {"code", "message", "detail", "correlation_id"}
