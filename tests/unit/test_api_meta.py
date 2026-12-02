"""``/meta`` -- the guard that keeps one vocabulary from becoming two.

The catalogue exists so the Mini App holds no label table of its own. That only
works if the catalogue is complete: an enum member with no entry here is a raw
``trailing_sl`` on the owner's screen, which is the exact failure
``test_notification_labels`` prevents for the bot.

So the load-bearing test is the parametrised one below, which walks every table
the endpoint serves against the enum it claims to describe.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from src.api.routers import meta
from src.config.settings import Settings
from src.domain.deny import DenyCode
from src.domain.enums import (
    AuditActor,
    BracketMode,
    BreakerState,
    ChannelKind,
    ChannelMode,
    EntryMode,
    EntryOrderType,
    Environment,
    ExchangeCode,
    ExitReason,
    HealthStatus,
    Language,
    LegKind,
    LegStatus,
    LeverageMode,
    MarginMode,
    NotificationKind,
    OnEdit,
    OnInsufficientMargin,
    OnUnprotected,
    OrderPurpose,
    OrderStatus,
    OrderType,
    ParserKind,
    PositionMode,
    RawMessageStatus,
    RiskMode,
    Side,
    SideFilter,
    SignalType,
    TargetKind,
    TradeMode,
    TradeStatus,
)
from src.parsing.reasons import OURS, RejectCode

pytestmark = pytest.mark.unit

#: Every name the endpoint serves, and the enum it must cover exactly. Written
#: out rather than derived, because a derived version would pass by construction
#: and prove nothing.
COVERAGE: list[tuple[str, type]] = [
    ("side", Side),
    ("trade_status", TradeStatus),
    ("trade_mode", TradeMode),
    ("exit_reason", ExitReason),
    ("bracket_mode", BracketMode),
    ("order_status", OrderStatus),
    ("order_type", OrderType),
    ("order_purpose", OrderPurpose),
    ("leg_kind", LegKind),
    ("leg_status", LegStatus),
    ("signal_type", SignalType),
    ("parser_kind", ParserKind),
    ("target_kind", TargetKind),
    ("raw_message_status", RawMessageStatus),
    ("channel_kind", ChannelKind),
    ("channel_mode", ChannelMode),
    ("environment", Environment),
    ("exchange", ExchangeCode),
    ("margin_mode", MarginMode),
    ("position_mode", PositionMode),
    ("health", HealthStatus),
    ("breaker", BreakerState),
    ("risk_mode", RiskMode),
    ("leverage_mode", LeverageMode),
    ("entry_mode", EntryMode),
    ("entry_order_type", EntryOrderType),
    ("on_insufficient_margin", OnInsufficientMargin),
    ("on_edit", OnEdit),
    ("on_unprotected", OnUnprotected),
    ("side_filter", SideFilter),
    ("notification_kind", NotificationKind),
    ("audit_actor", AuditActor),
    ("language", Language),
    ("deny_code", DenyCode),
    ("reject_code", RejectCode),
]


@pytest.fixture(scope="module")
def client() -> TestClient:
    from src.api.app import create_app

    return TestClient(create_app(Settings()))


@pytest.mark.parametrize(("name", "enum"), COVERAGE, ids=lambda arg: getattr(arg, "__name__", ""))
def test_the_catalogue_covers_every_member_of_every_enum(name: str, enum: type) -> None:
    served = meta.CATALOGUE.enums[name]
    assert {entry.value for entry in served} == {member.value for member in enum}
    for entry in served:
        assert entry.fa and entry.en, f"{name}.{entry.value} is missing a label"


def test_the_two_languages_are_actually_different_text() -> None:
    """Catches a table where the English was pasted into the Persian column.

    The exceptions are real: a venue's brand name and a language's endonym are
    the same string in both, and forcing them apart would be worse.
    """
    same_by_design = {("exchange", "bingx"), ("exchange", "toobit"), ("language", "en")}
    for name, values in meta.CATALOGUE.enums.items():
        for entry in values:
            if (name, entry.value) in same_by_design:
                continue
            assert entry.fa != entry.en, f"{name}.{entry.value} is untranslated"


def test_only_reject_codes_carry_a_group() -> None:
    """`group` splits one enum in half, and only one enum has halves.

    A group appearing anywhere else means somebody reached for the field as a
    general-purpose tag, which is how a wire contract acquires a second meaning
    nobody documented.
    """
    for name, values in meta.CATALOGUE.enums.items():
        for entry in values:
            if name == "reject_code":
                assert entry.group in {"bot", "message"}, f"{entry.value} has no group"
            else:
                assert entry.group is None, f"{name}.{entry.value} should not have a group"


def test_the_group_says_which_refusals_were_the_bots_own() -> None:
    """The half that matters: a message that was never read.

    The Mini App draws these differently and says the signal does not need
    fixing, so a code landing in the wrong half tells the owner to edit a
    message that is already correct -- or, worse, blames their message for the
    bot's outage, which is the exact defect this enum was added to end.
    """
    served = {entry.value: entry.group for entry in meta.CATALOGUE.enums["reject_code"]}
    assert served["llm_unavailable"] == "bot"
    assert served["no_model"] == "bot"
    assert served["stop_wrong_side"] == "message"
    assert {value for value, group in served.items() if group == "bot"} == {
        code.value for code in OURS
    }


def test_only_notification_kinds_carry_an_icon() -> None:
    """The glyph is for a notification shade; nothing else is triaged by eye."""
    for name, values in meta.CATALOGUE.enums.items():
        for entry in values:
            if name == "notification_kind":
                assert entry.icon, f"{entry.value} has no icon"
            else:
                assert entry.icon is None, f"{name}.{entry.value} should not have an icon"


def test_the_deny_codes_are_there_because_they_are_the_common_question(
    client: TestClient,
) -> None:
    """ "Why didn't it trade" has to be answerable without a second request."""
    codes = {
        entry["value"] for entry in client.get("/api/v1/meta/enums").json()["enums"]["deny_code"]
    }
    assert "daily_sl_limit" in codes
    assert codes == {code.value for code in DenyCode}


# ---------------------------------------------------------------------------
# Caching -- this is the first request the app makes and every screen waits on it
# ---------------------------------------------------------------------------


def test_the_catalogue_is_revalidated_rather_than_held_for_a_day(client: TestClient) -> None:
    """A fresh `max-age` response is never revalidated, so its ETag is never read.

    This URL does not change across a deploy -- unlike `index.html`, which is
    `no-store`, and unlike every asset, whose filename carries a content hash.
    So under `max-age=86400` a client that fetched the vocabulary an hour before
    a release kept the old one for twenty-three more, and rendered every new
    code as its own machine name in the middle of a Persian screen.

    `no-cache` still caches; it just asks first, and the answer is a 304.
    """
    headers = client.get("/api/v1/meta/enums").headers
    assert "no-cache" in headers["Cache-Control"]
    assert "max-age" not in headers["Cache-Control"]
    assert headers["ETag"]


def test_a_client_that_already_has_it_gets_a_304(client: TestClient) -> None:
    first = client.get("/api/v1/meta/enums")
    assert first.status_code == 200
    etag = first.headers["ETag"]

    again = client.get("/api/v1/meta/enums", headers={"If-None-Match": etag})
    assert again.status_code == 304
    assert not again.content


def test_a_stale_etag_gets_the_body(client: TestClient) -> None:
    response = client.get("/api/v1/meta/enums", headers={"If-None-Match": '"stale"'})
    assert response.status_code == 200


def test_the_etag_is_stable_across_restarts(client: TestClient) -> None:
    """A timestamp in the payload would break caching on every deploy."""
    assert meta.CATALOGUE.generated_at.year == 1970


# ---------------------------------------------------------------------------
# Venues
# ---------------------------------------------------------------------------


def test_the_venue_list_tells_the_form_which_fields_to_draw(client: TestClient) -> None:
    """The Mini App must not hardcode BingX, or adding a venue becomes a release."""
    venues = {venue["code"]: venue for venue in client.get("/api/v1/meta/venues").json()["venues"]}

    bingx = venues["bingx"]
    assert [field["name"] for field in bingx["credential_fields"]] == ["api_key", "api_secret"]
    assert all(field["secret"] for field in bingx["credential_fields"])
    # One key reaches both the live and the demo venue -- the fact that forced
    # ``environment`` into the account's unique constraint.
    assert set(bingx["environments"]) == {"live", "testnet"}
    assert bingx["shared_credential"] is True


def test_the_paper_venue_asks_for_no_credentials(client: TestClient) -> None:
    venues = {venue["code"]: venue for venue in client.get("/api/v1/meta/venues").json()["venues"]}
    assert venues["paper"]["credential_fields"] == []
    assert venues["paper"]["environments"] == ["paper"]


def test_toobit_is_absent_because_it_has_no_adapter(client: TestClient) -> None:
    """Deferred by ADR-004. It has a label, so it can be *named*, not selected."""
    codes = {venue["code"] for venue in client.get("/api/v1/meta/venues").json()["venues"]}
    assert "toobit" not in codes
    assert "toobit" in {entry.value for entry in meta.CATALOGUE.enums["exchange"]}
