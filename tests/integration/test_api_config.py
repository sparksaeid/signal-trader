"""``/channels``, ``/routes``, ``/risk-profiles``.

The property worth pinning down is mode resolution. ``channel.mode`` is
nullable and means "inherit", so the screen has to show both what the row says
and what it resolves to -- and the resolution has to be the *same function* the
router uses at trade time, or the settings screen and the signal disagree about
where a signal goes.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import sessionmaker

from src.db.models.account import ExchangeAccount
from src.db.models.channel import Channel
from src.db.models.message import RawMessage
from src.db.models.owner import Owner, OwnerDefaults
from src.db.models.signal import ParsedSignal
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    ChannelKind,
    ChannelMode,
    Environment,
    ExchangeCode,
    Language,
    SignalType,
)
from src.ingestion.identity import bare_chat_id
from tests.support.api import OWNER_TG, bearer, build_app, client
from tests.support.billing import seed_subscription

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture(scope="module")
def app() -> FastAPI:
    return build_app()


@pytest_asyncio.fixture
async def api_owner(session: AsyncSession) -> Owner:
    row = Owner(
        telegram_user_id=OWNER_TG,
        username="saeid",
        first_name="Saeid",
        language=Language.FA,
        timezone="Asia/Tehran",
    )
    session.add(row)
    await session.flush()
    await seed_subscription(session, row)
    return row


@pytest_asyncio.fixture
async def account(session: AsyncSession, api_owner: Owner) -> ExchangeAccount:
    row = ExchangeAccount(
        owner_id=api_owner.id,
        label="bingx-testnet",
        exchange_code=ExchangeCode.BINGX,
        environment=Environment.TESTNET,
        is_enabled=True,
        priority=1,
        default_leverage=5,
    )
    session.add(row)
    await session.flush()
    return row


@pytest_asyncio.fixture
async def channel(session: AsyncSession, api_owner: Owner, account) -> Channel:
    row = Channel(
        owner_id=api_owner.id,
        tg_chat_id=-100777,
        title="سیگنال های تستی برای ربات",
        kind=ChannelKind.CHANNEL,
        is_enabled=True,
    )
    session.add(row)
    session.add(
        OwnerDefaults(
            owner_id=api_owner.id,
            default_channel_mode=ChannelMode.MONITORING,
            monitoring_account_id=account.id,
            default_size_multiplier=Decimal(1),
        )
    )
    await session.flush()
    return row


@pytest.fixture
def factory(db_conn: AsyncConnection, api_owner: Owner) -> UnitOfWorkFactory:
    maker = sessionmaker(
        bind=db_conn,
        class_=AsyncSession,
        expire_on_commit=False,
        join_transaction_mode="create_savepoint",
    )
    return UnitOfWorkFactory(maker, int(api_owner.id))  # type: ignore[arg-type]


@pytest.fixture
def auth(api_owner: Owner) -> dict[str, str]:
    return bearer(int(api_owner.id))


class TestChannels:
    async def test_inherit_is_shown_as_inherit_and_as_what_it_resolves_to(
        self, app, factory, auth, channel
    ) -> None:
        """Both, because each answers a different question.

        ``mode: null`` is what the row says and is a real choice. The owner
        still needs to read that it currently means "monitoring", and a screen
        showing only one of the two makes the other impossible.
        """
        async with client(app, factory) as http:
            body = (await http.get("/api/v1/channels", headers=auth)).json()

        row = body[0]
        assert row["mode"] is None, "the column says inherit"
        assert row["effective_mode"] == ChannelMode.MONITORING.value, "and it means this"

    async def test_the_counts_are_the_channels_own_rows(
        self, app, factory, auth, channel, session: AsyncSession, api_owner: Owner
    ) -> None:
        """The client's test channel said "0 signals" after eight posts and seven
        trades, 2026-09-14: the counters were a JSON field nothing ever wrote."""
        for message_id, revision, parse in (
            (1, 0, "signal"),
            (2, 0, "signal"),
            (2, 1, None),  # an edit of post 2 -- not a second post
            (3, 0, "refused"),  # parsed, and the parse was refused
            (4, 0, None),  # a post that was never a signal
        ):
            raw = RawMessage(
                owner_id=api_owner.id,
                channel_id=channel.id,
                tg_chat_id=channel.tg_chat_id,
                tg_message_id=message_id,
                edit_revision=revision,
                text_body=f"post {message_id} revision {revision}",
            )
            session.add(raw)
            await session.flush()
            if parse is not None:
                session.add(
                    ParsedSignal(
                        owner_id=api_owner.id,
                        raw_message_id=raw.id,
                        signal_type=SignalType.OPEN,
                        confidence=Decimal("0.9"),
                        reject_reason="no stop" if parse == "refused" else None,
                    )
                )
        await session.flush()

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/channels", headers=auth)).json()

        assert (body[0]["messages_seen"], body[0]["signals_parsed"]) == (4, 2)

    async def test_setting_a_mode_overrides_the_default(self, app, factory, auth, channel) -> None:
        async with client(app, factory) as http:
            body = (
                await http.patch(
                    f"/api/v1/channels/{int(channel.id)}",
                    headers=auth,
                    json={"mode": ChannelMode.TRADING.value},
                )
            ).json()

        assert body["mode"] == ChannelMode.TRADING.value
        assert body["effective_mode"] == ChannelMode.TRADING.value

    async def test_clearing_a_mode_hands_the_decision_back(
        self, app, factory, auth, channel
    ) -> None:
        """``null`` is a value here, not an omission -- so it must survive the
        round trip rather than being dropped as "unset"."""
        async with client(app, factory) as http:
            await http.patch(
                f"/api/v1/channels/{int(channel.id)}",
                headers=auth,
                json={"mode": ChannelMode.TRADING.value},
            )
            body = (
                await http.patch(
                    f"/api/v1/channels/{int(channel.id)}", headers=auth, json={"mode": None}
                )
            ).json()

        assert body["mode"] is None
        assert body["effective_mode"] == ChannelMode.MONITORING.value

    async def test_a_disabled_channel_is_still_listed(self, app, factory, auth, channel) -> None:
        async with client(app, factory) as http:
            await http.patch(
                f"/api/v1/channels/{int(channel.id)}", headers=auth, json={"is_enabled": False}
            )
            body = (await http.get("/api/v1/channels", headers=auth)).json()

        assert len(body) == 1
        assert body[0]["is_enabled"] is False


class TestRoutes:
    async def test_a_cell_can_be_set_without_knowing_whether_it_exists(
        self, app, factory, auth, channel, account
    ) -> None:
        """PUT on the collection: the client expresses "this channel, this
        account, on" and should not have to look up a row id to say it."""
        async with client(app, factory) as http:
            first = await http.put(
                "/api/v1/routes",
                headers=auth,
                json={
                    "channel_id": int(channel.id),
                    "account_id": int(account.id),
                    "is_enabled": True,
                },
            )
            second = await http.put(
                "/api/v1/routes",
                headers=auth,
                json={
                    "channel_id": int(channel.id),
                    "account_id": int(account.id),
                    "is_enabled": False,
                },
            )

        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["route_id"] == second.json()["route_id"], "one cell, not two"
        assert second.json()["is_enabled"] is False

    async def test_the_matrix_names_the_account(self, app, factory, auth, channel, account) -> None:
        async with client(app, factory) as http:
            await http.put(
                "/api/v1/routes",
                headers=auth,
                json={"channel_id": int(channel.id), "account_id": int(account.id)},
            )
            body = (await http.get("/api/v1/routes", headers=auth)).json()

        assert body[0]["account_label"] == "bingx-testnet"

    async def test_routing_to_a_channel_that_does_not_exist_is_a_404(
        self, app, factory, auth, account
    ) -> None:
        async with client(app, factory) as http:
            resp = await http.put(
                "/api/v1/routes",
                headers=auth,
                json={"channel_id": 999999, "account_id": int(account.id)},
            )
        assert resp.status_code == 404


class TestRiskProfiles:
    async def test_the_default_comes_first(self, app, factory, auth, session, api_owner) -> None:
        """It is the one the owner reads most, and the one every unrouted
        signal is sized against."""
        from src.db.models.risk_profile import RiskProfile
        from src.domain.enums import EntryOrderType

        for name, is_default in (("aggressive", False), ("محافظه‌کارانه", True)):
            session.add(
                RiskProfile(
                    owner_id=api_owner.id,
                    name=name,
                    is_default=is_default,
                    risk_value=Decimal(1),
                    tp_count=3,
                    tp_shares=[Decimal(50), Decimal(30), Decimal(20)],
                    max_entries=1,
                    entry_allocation=[Decimal(100)],
                    order_type=EntryOrderType.MARKET,
                )
            )
        await session.flush()

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        assert body[0]["is_default"] is True
        assert body[0]["name"] == "محافظه‌کارانه"

    async def test_every_rule_travels(self, app, factory, auth, session, api_owner) -> None:
        """Anything left out of this response is a rule the owner cannot reach.

        Derived from the model rather than from a list written by hand. The list
        version of this test passed while ``side_filter`` and ``on_unprotected``
        were both settable on the model and absent from the schema -- rules an
        owner could be refused by and could not read. A hand-written list only
        ever checks the fields somebody already remembered.
        """
        from src.db.models.risk_profile import RiskProfile
        from src.domain.enums import EntryOrderType

        session.add(
            RiskProfile(
                owner_id=api_owner.id,
                name="default",
                is_default=True,
                risk_value=Decimal(1),
                tp_count=3,
                tp_shares=[Decimal(50), Decimal(30), Decimal(20)],
                max_entries=1,
                entry_allocation=[Decimal(100)],
                order_type=EntryOrderType.MARKET,
            )
        )
        await session.flush()

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        #: Bookkeeping rather than rules. ``id`` is renamed to ``profile_id`` by
        #: the schema and every other name here is the row's own plumbing, not
        #: something the owner sets.
        bookkeeping = {"id", "owner_id", "created_at", "updated_at"}
        columns = {c.name for c in RiskProfile.__table__.columns} - bookkeeping
        missing = sorted(columns - set(body[0]))

        assert missing == [], f"settable on the model, unreachable over the API: {missing}"


class TestRiskProfileEdits:
    """``PATCH /risk-profiles/{id}`` -- the endpoint that makes the screen honest.

    Before it existed the Mini App's gates sheet held its own defaults, edited
    them in component state, and popped a "saved" toast on a button that wrote
    nothing. An owner could raise a notional cap, be told it was saved, and go
    on trading under the old one.
    """

    @pytest_asyncio.fixture
    async def profile(self, session: AsyncSession, api_owner: Owner):
        from src.db.models.risk_profile import RiskProfile
        from src.domain.enums import EntryOrderType

        row = RiskProfile(
            owner_id=api_owner.id,
            name="default",
            is_default=True,
            risk_value=Decimal(1),
            tp_count=3,
            tp_shares=[Decimal(50), Decimal(30), Decimal(20)],
            max_entries=1,
            entry_allocation=[Decimal(100)],
            order_type=EntryOrderType.MARKET,
            max_leverage=20,
            max_open_positions=5,
            daily_sl_limit=3,
        )
        session.add(row)
        await session.flush()
        return row

    async def test_a_saved_gate_is_actually_saved(self, app, factory, auth, profile) -> None:
        """The whole reason this endpoint exists: read back what was written."""
        async with client(app, factory) as http:
            written = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"max_leverage": 10, "max_open_positions": 3},
            )
            assert written.status_code == 200
            assert written.json()["max_leverage"] == 10

            # Read back through the list, not from the write's own response: an
            # endpoint that echoed its input would pass the assertion above
            # while having persisted nothing.
            listed = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        assert listed[0]["max_leverage"] == 10
        assert listed[0]["max_open_positions"] == 3

    async def test_order_expiry_and_trailing_are_settable(
        self, app, factory, auth, profile
    ) -> None:
        """The client, 2026-09-16: neither could be set from the app."""
        ladder = [
            {"index": 1, "action": "sl_to_entry", "offset_pct": "0.1"},
            {"index": 2, "action": "sl_to_tp", "tp_index": 1},
            {"index": 3, "action": "sl_to_tp", "tp_index": 2},
        ]
        async with client(app, factory) as http:
            written = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={
                    "signal_expiration_minutes": 180,
                    "trailing_enabled": True,
                    "trailing_rules": ladder,
                },
            )
            assert written.status_code == 200, written.text
            listed = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        saved = listed[0]
        assert saved["signal_expiration_minutes"] == 180
        assert saved["trailing_enabled"] is True
        assert [(r["index"], r["action"], r.get("tp_index")) for r in saved["trailing_rules"]] == [
            (1, "sl_to_entry", None),
            (2, "sl_to_tp", 1),
            (3, "sl_to_tp", 2),
        ]
        assert saved["trailing_rules"][0]["offset_pct"] == "0.1"

    @pytest.mark.parametrize(
        "rules",
        [
            [{"index": 2, "action": "sl_to_tp", "tp_index": 2}],
            [{"index": 1, "action": "sl_to_tp"}],
            [{"index": 1, "action": "sl_to_entry"}, {"index": 1, "action": "sl_to_entry"}],
        ],
        ids=["a-later-target", "no-target-named", "two-rules-one-target"],
    )
    async def test_a_trailing_rule_the_engine_cannot_use_is_refused(
        self, app, factory, auth, profile, rules
    ) -> None:
        async with client(app, factory) as http:
            refused = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"trailing_rules": rules},
            )
        assert refused.status_code == 422

    async def test_risk_above_its_ceiling_raises_the_ceiling(
        self, app, factory, auth, profile
    ) -> None:
        async with client(app, factory) as http:
            written = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"risk_mode": "percent_balance", "risk_value": "11"},
            )
        assert written.status_code == 200, written.text
        assert written.json()["max_risk_pct"] == "11"

    async def test_what_was_not_sent_is_not_touched(self, app, factory, auth, profile) -> None:
        """A profile has forty-odd fields and the sheet edits four.

        Without ``exclude_unset`` every save would write the client's whole
        picture back, silently reverting anything changed elsewhere since it
        loaded -- including by the bot.
        """
        async with client(app, factory) as http:
            await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"max_leverage": 10},
            )
            body = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        assert body[0]["max_open_positions"] == 5, "an untouched rule was overwritten"
        assert body[0]["daily_sl_limit"] == 3

    async def test_a_limit_can_be_removed_as_well_as_changed(
        self, app, factory, auth, profile
    ) -> None:
        """``null`` means "no limit", and it has to be distinguishable from
        "leave it alone" -- both of which arrive as an absent number otherwise."""
        async with client(app, factory) as http:
            await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"max_total_notional_usd": "5000"},
            )
            listed = (await http.get("/api/v1/risk-profiles", headers=auth)).json()
            assert listed[0]["max_total_notional_usd"] == "5000"

            await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"max_total_notional_usd": None},
            )
            cleared = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        assert cleared[0]["max_total_notional_usd"] is None

    async def test_an_impossible_leverage_is_refused_by_name(
        self, app, factory, auth, profile
    ) -> None:
        """422 naming the field, not a 500 naming a database constraint.

        The owner is on a phone. "max_leverage" is something they can act on;
        "IntegrityError" is not.
        """
        async with client(app, factory) as http:
            refused = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"max_leverage": 0},
            )

        assert refused.status_code == 422
        assert "max_leverage" in refused.text

    async def test_a_risk_value_of_zero_is_refused(self, app, factory, auth, profile) -> None:
        """Risk-per-trade of zero sizes every position at nothing, which reads
        on the screen as a bot that has silently stopped trading."""
        async with client(app, factory) as http:
            refused = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"risk_value": "0"},
            )

        assert refused.status_code == 422

    async def test_widening_a_cap_is_written_to_the_audit_log(
        self, app, factory, auth, profile, session
    ) -> None:
        """These are the rules that decide whether money moves.

        "Who widened the cap, and when" has to be answerable afterwards rather
        than reconstructed from behaviour.
        """
        from sqlalchemy import select

        from src.db.models.ops import AuditLog

        async with client(app, factory) as http:
            await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"max_total_notional_usd": "999999"},
            )

        rows = (
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == "risk_profile.updated")
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert rows[0].after["max_total_notional_usd"] == "999999"

    async def test_a_profile_that_is_not_there_is_a_404(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            missing = await http.patch(
                "/api/v1/risk-profiles/999999", headers=auth, json={"max_leverage": 10}
            )

        assert missing.status_code == 404

    async def test_lowering_the_ceiling_under_the_setting_is_not_a_500(
        self, app, factory, auth, profile
    ) -> None:
        """The fixture runs at leverage 5 under a ceiling of 20.

        ``max_leverage >= leverage`` is a CHECK, the stepper's floor is 1, and
        ``leverage`` has no row on the gates sheet at all -- so dragging the
        *ceiling* to 2 was one tap from an ``IntegrityError`` escaping as a 500,
        on the screen whose whole job is to make the rules feel safe to touch.

        Repaired rather than refused: a 422 saying "lower your leverage first"
        would name a control the owner does not have.
        """
        async with client(app, factory) as http:
            written = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"max_leverage": 2},
            )
            assert written.status_code == 200, written.text

            listed = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        assert listed[0]["max_leverage"] == 2
        assert listed[0]["leverage"] == 2, "the setting must come down with its ceiling"

    async def test_more_entries_gets_an_allocation_that_matches(
        self, app, factory, auth, profile
    ) -> None:
        """``array_length(entry_allocation, 1) = max_entries`` is the other CHECK.

        The allocation has no screen either, so the owner cannot be asked to
        keep it consistent -- and without ``max_entries`` being settable at all,
        "ladder" placed exactly the one order ``first_only`` would have placed.
        """
        async with client(app, factory) as http:
            written = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"entry_mode": "ladder", "max_entries": 3},
            )
            assert written.status_code == 200, written.text

            listed = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        assert listed[0]["max_entries"] == 3
        assert len(listed[0]["entry_allocation"]) == 3
        assert sum(Decimal(share) for share in listed[0]["entry_allocation"]) == Decimal(100)

    async def test_the_ladder_the_owner_edits_can_actually_be_saved(
        self, app, factory, auth, profile
    ) -> None:
        """The shares sheet had sliders, a lock per rung, an add button -- and a
        Save that called nothing and popped a success toast.

        `tp_shares` was not on `RiskProfileUpdate` at all, so there was no way
        to send it even had the button tried. The owner set 50/30/20 to
        40/40/20, was told it was saved, and went on trading 50/30/20.
        """
        async with client(app, factory) as http:
            written = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"tp_shares": ["40", "40", "20"]},
            )
            assert written.status_code == 200, written.text

            listed = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        assert [Decimal(s) for s in listed[0]["tp_shares"]] == [
            Decimal(40),
            Decimal(40),
            Decimal(20),
        ]

    async def test_the_target_count_follows_the_ladder_it_describes(
        self, app, factory, auth, profile
    ) -> None:
        """``array_length(tp_shares, 1) = tp_count`` is a CHECK, and the screen
        edits the array. Adding a rung has to move the count with it or the
        write is refused by the database."""
        async with client(app, factory) as http:
            written = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"tp_shares": ["25", "25", "25", "25"]},
            )
            assert written.status_code == 200, written.text

            listed = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        assert listed[0]["tp_count"] == 4, "the count is derived from the array"
        assert len(listed[0]["tp_shares"]) == 4

    @pytest.mark.parametrize(
        ("shares", "why"),
        [
            (["40", "40", "40"], "adds up to 120"),
            (["50", "50", "50", "50", "50", "50"], "six rungs, past the CHECK's five"),
            (["100", "0"], "a rung of nothing is not a rung"),
        ],
    )
    async def test_an_impossible_ladder_is_a_422_not_a_500(
        self, app, factory, auth, profile, shares, why
    ) -> None:
        """Refused by the schema, so the owner reads what is wrong with the
        ladder rather than the name of a database constraint."""
        async with client(app, factory) as http:
            written = await http.patch(
                f"/api/v1/risk-profiles/{profile.id}",
                headers=auth,
                json={"tp_shares": shares},
            )
        assert written.status_code == 422, f"{why}: {written.status_code} {written.text}"

    async def test_the_repair_is_audited_with_the_edit_that_caused_it(
        self, app, factory, auth, profile, session
    ) -> None:
        """A field the owner did not send still changed, so the record says so.

        Silently adjusting `leverage` and leaving it out of the audit row would
        make the history claim the ceiling moved on its own.
        """
        from sqlalchemy import select

        from src.db.models.ops import AuditLog

        async with client(app, factory) as http:
            await http.patch(
                f"/api/v1/risk-profiles/{profile.id}", headers=auth, json={"max_leverage": 2}
            )

        row = (
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == "risk_profile.updated")
                )
            )
            .scalars()
            .one()
        )
        assert row.after["leverage"] == "2"
        assert row.before["leverage"] == "5"

    async def test_an_ordinary_edit_records_only_what_was_sent(
        self, app, factory, auth, profile, session
    ) -> None:
        # The repair must not fire on every save. A `leverage` line in the
        # history of a change that did not touch leverage is noise in the one
        # record that has to stay readable.
        from sqlalchemy import select

        from src.db.models.ops import AuditLog

        async with client(app, factory) as http:
            await http.patch(
                f"/api/v1/risk-profiles/{profile.id}", headers=auth, json={"daily_sl_limit": 4}
            )

        row = (
            (
                await session.execute(
                    select(AuditLog).where(AuditLog.action == "risk_profile.updated")
                )
            )
            .scalars()
            .one()
        )
        assert set(row.after) == {"daily_sl_limit"}

    async def test_the_templates_apply_without_a_refusal(self, app, factory, auth, profile) -> None:
        """Every template, posted exactly as ``/meta/risk-templates`` serves it.

        ``ApiRequest`` sets ``extra="forbid"``, so a template carrying a gate
        the schema does not accept is a save that always 422s -- which is how
        ``max_entries`` would have been discovered by the client, on the VPS,
        rather than here.
        """
        from src.api.routers.meta import _TEMPLATES_BODY

        async with client(app, factory) as http:
            for template in _TEMPLATES_BODY["templates"]:
                applied = await http.patch(
                    f"/api/v1/risk-profiles/{profile.id}",
                    headers=auth,
                    json=template["gates"],
                )
                assert applied.status_code == 200, f"{template['code']}: {applied.text}"

            listed = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        # The last one applied is a broker posture: one entry and one target,
        # not a three-step ladder the terminal cannot hold.
        last = _TEMPLATES_BODY["templates"][-1]
        assert listed[0]["entry_mode"] == last["gates"]["entry_mode"]
        assert listed[0]["max_entries"] == last["gates"]["max_entries"]
        assert len(listed[0]["entry_allocation"]) == last["gates"]["max_entries"]


class TestNotificationPreferences:
    """``/config/notifications`` -- switches that were switches on screen only.

    The settings sheet rendered eight toggles backed by a local `useState`.
    Turning one off changed a boolean in a component and nothing else: the
    notification still arrived, and the switch still looked off next time the
    sheet opened.
    """

    async def test_nothing_is_muted_to_begin_with(self, app, factory, auth) -> None:
        """An owner who has never opened the screen gets everything."""
        async with client(app, factory) as http:
            body = (await http.get("/api/v1/notifications", headers=auth)).json()

        assert body["muted"] == []
        assert "tp_hit" in body["silenceable"]

    async def test_the_alerts_that_matter_are_not_offered(self, app, factory, auth) -> None:
        """The screen renders a switch only where the server says there is one.

        A toggle for "position unprotected" that the server ignores is worse
        than no toggle: it reads as off while the alert keeps arriving, or --
        worse -- the owner believes they have silenced something and stops
        looking for it.
        """
        async with client(app, factory) as http:
            body = (await http.get("/api/v1/notifications", headers=auth)).json()

        for critical in ("protection_failed", "kill_switch", "system_error", "account_unhealthy"):
            assert critical not in body["silenceable"], f"{critical} must not be silenceable"

    async def test_a_muted_kind_still_reaches_the_screen(
        self, app, factory, auth, session, api_owner
    ) -> None:
        """Muting is about Telegram, not about the owner's own app.

        This used to be enforced at ``enqueue``: a muted kind returned ``None``
        before the insert and no row existed at all. The reasoning was sound as
        far as it went -- one chokepoint rather than a preference each of twenty
        call sites has to remember -- but the row stopped being only a Telegram
        message. It is also what the dispatcher publishes to the open Mini Apps,
        so silencing "target hit" in Telegram silenced the positions *screen*,
        and the owner's way out of that was to turn the notification back on.

        The chokepoint is still one place; it moved to the only place a Telegram
        message is actually sent. The row is written either way.
        """
        from sqlalchemy import select

        from src.db.models.ops import NotificationOutbox
        from src.domain.enums import NotificationKind

        async with client(app, factory) as http:
            saved = await http.put(
                "/api/v1/notifications", headers=auth, json={"muted": ["tp_hit"]}
            )
            assert saved.status_code == 200

        async with factory() as uow:
            muted = await uow.outbox.enqueue(kind=NotificationKind.TP_HIT, payload={})
            kept = await uow.outbox.enqueue(kind=NotificationKind.POSITION_OPENED, payload={})

        assert muted is not None, "the screen needs the row even when Telegram does not"
        assert kept is not None

        rows = (await session.execute(select(NotificationOutbox))).scalars().all()
        assert {row.kind for row in rows} == {
            NotificationKind.TP_HIT,
            NotificationKind.POSITION_OPENED,
        }

    async def test_and_the_dispatcher_does_not_send_it(self, app, factory, auth, api_owner) -> None:
        """The other half: the row exists, and Telegram never sees it."""
        import datetime as dt

        from src.domain.enums import NotificationKind, NotificationTransport
        from src.notifications.dispatcher import OutboxDispatcher
        from src.notifications.render import Renderer
        from src.notifications.transport import Transport

        sent: list[str] = []

        class Recording(Transport):
            async def send(self, delivery) -> None:
                sent.append(delivery.kind.value)

        published: list[str] = []

        class Screens:
            def publish(self, kind: str, payload: dict) -> None:
                published.append(kind)

        async with client(app, factory) as http:
            await http.put("/api/v1/notifications", headers=auth, json={"muted": ["tp_hit"]})

        async with factory() as uow:
            await uow.outbox.enqueue(kind=NotificationKind.TP_HIT, payload={})
            await uow.outbox.enqueue(kind=NotificationKind.POSITION_OPENED, payload={})

        # Built empty rather than loaded: `Renderer.load` reads template files
        # off disk, which blockbuster correctly refuses inside a coroutine, and
        # what this test asserts is routing rather than wording.
        dispatcher = OutboxDispatcher(
            factory,
            # `datetime.UTC`, not `ZoneInfo`: loading a zone reads tzdata off
            # disk, and this is a coroutine.
            Renderer(templates={}, timezone=dt.UTC),  # type: ignore[arg-type]
            {NotificationTransport.TELEGRAM: Recording()},
            screens=Screens(),  # type: ignore[arg-type]
        )
        await dispatcher.drain_once()

        assert sent == ["position_opened"], "the muted kind must not be sent"
        assert sorted(published) == [
            "notification.position_opened",
            "notification.tp_hit",
        ], "both reach the screen"

    async def test_an_unprotected_position_is_queued_even_if_asked_otherwise(
        self, app, factory, auth, session, api_owner
    ) -> None:
        """Written straight into the defaults row, bypassing the endpoint.

        The API refuses this, but the repository is the last gate before the
        row is written and it must hold on its own.
        """
        from sqlalchemy import select

        from src.db.models.ops import NotificationOutbox
        from src.domain.enums import NotificationKind

        async with factory() as uow:
            await uow.defaults.update(
                api_owner.id, muted_notifications=["protection_failed", "kill_switch"]
            )

        async with factory() as uow:
            queued = await uow.outbox.enqueue(kind=NotificationKind.PROTECTION_FAILED, payload={})

        assert queued is not None
        rows = (await session.execute(select(NotificationOutbox))).scalars().all()
        assert len(rows) == 1

    async def test_silencing_the_unsilenceable_is_refused_not_ignored(
        self, app, factory, auth
    ) -> None:
        """Accepting and dropping half the request would leave the owner with a
        switch that looks off and an alert that keeps arriving."""
        async with client(app, factory) as http:
            refused = await http.put(
                "/api/v1/notifications",
                headers=auth,
                json={"muted": ["tp_hit", "kill_switch"]},
            )
            after = (await http.get("/api/v1/notifications", headers=auth)).json()

        assert refused.status_code == 422
        assert "kill_switch" in refused.text
        # And nothing was half-applied.
        assert after["muted"] == []

    async def test_the_set_is_replaced_rather_than_added_to(self, app, factory, auth) -> None:
        """The screen is a page of switches saved together, so a PUT of the
        whole set is what un-muting looks like."""
        async with client(app, factory) as http:
            await http.put(
                "/api/v1/notifications", headers=auth, json={"muted": ["tp_hit", "sl_hit"]}
            )
            await http.put("/api/v1/notifications", headers=auth, json={"muted": ["tp_hit"]})
            body = (await http.get("/api/v1/notifications", headers=auth)).json()

        assert body["muted"] == ["tp_hit"]


class FakeEntity:
    """What Telethon hands back for a channel, in the parts this code reads."""

    def __init__(self, id: int, title: str, username: str | None = None) -> None:
        self.id = id
        self.title = title
        self.username = username
        self.access_hash = 999
        self.participants_count = 12
        self.broadcast = True
        self.megagroup = False


class FakeListener:
    """The Telegram session, without Telegram.

    Stands where `TelethonListener` stands on `app.state`. The endpoints only
    ever use `dialogs()` and `get_entity()`, which is the whole point of
    `EntityResolver` being a Protocol.
    """

    def __init__(self, entities: list[FakeEntity] | None = None, *, connected: bool = True) -> None:
        self.entities = entities or []
        self.connected = connected

    async def dialogs(self, limit: int = 300) -> list[FakeEntity]:
        if not self.connected:
            raise RuntimeError("the Telegram listener is not connected")
        return self.entities

    async def get_entity(self, target: str | int) -> FakeEntity:
        if not self.connected:
            raise RuntimeError("the Telegram listener is not connected")
        wanted = int(target)
        for entity in self.entities:
            if entity.id == wanted:
                return entity
        raise LookupError(target)


class TestDialogs:
    """The tap-to-add list, which is the primary route into watching a channel.

    Typing a username is the fallback: it invites typos, and a private channel
    has no username to type -- but it is in this list, because the account is
    already a member of it.
    """

    async def test_it_lists_what_the_account_can_read(self, app, factory, auth) -> None:
        app.state.listener = FakeListener([FakeEntity(111, "Alpha Signals", "alpha")])
        try:
            async with client(app, factory) as http:
                body = (await http.get("/api/v1/dialogs", headers=auth)).json()
        finally:
            del app.state.listener

        assert [d["title"] for d in body] == ["Alpha Signals"]
        assert body[0]["tg_chat_id"] == 111
        assert body[0]["already_added"] is False

    async def test_it_prefers_the_tenants_own_listener(self, app, factory, auth) -> None:
        """In the multi-tenant app the listener lives under the owner, not app.state.

        The picker called the legacy single-tenant slot and got a 503 on every
        real deployment, so no channel could be added from the Mini App at all.
        """
        tenant_listener = FakeListener([FakeEntity(111, "Tenant Signals")])

        class Supervisor:
            def listener_for(self, owner_id: int) -> FakeListener:
                assert owner_id
                return tenant_listener

        app.state.tenant_supervisor = Supervisor()
        app.state.listener = FakeListener([FakeEntity(999, "Preview Signals")])
        try:
            async with client(app, factory) as http:
                body = (await http.get("/api/v1/dialogs", headers=auth)).json()
        finally:
            del app.state.tenant_supervisor
            del app.state.listener

        assert [d["title"] for d in body] == ["Tenant Signals"]

    async def test_one_already_watched_is_marked_not_hidden(
        self, app, factory, auth, channel
    ) -> None:
        """The list has to match what the owner sees in their own Telegram.

        Filtering the registered ones out means a channel they can see is
        missing here, which reads as "this app cannot see it".
        """
        app.state.listener = FakeListener(
            [FakeEntity(channel.tg_chat_id, channel.title), FakeEntity(222, "Beta")]
        )
        try:
            async with client(app, factory) as http:
                body = (await http.get("/api/v1/dialogs", headers=auth)).json()
        finally:
            del app.state.listener

        # The fixture's row is stored in the -100 form and the dialog list
        # reports bare ids. They are the same channel, and treating them as two
        # is the silent failure src.ingestion.identity exists to prevent -- here
        # it would offer the owner a channel they already watch, and adding it
        # would write a second row routing the same signal twice.
        marked = {d["tg_chat_id"]: d["already_added"] for d in body}
        assert marked[bare_chat_id(channel.tg_chat_id)] is True
        assert marked[222] is False
        # Unregistered first: the list exists to add things.
        assert body[0]["already_added"] is False

    async def test_no_session_is_a_503_rather_than_an_empty_list(self, app, factory, auth) -> None:
        """An empty list would read as "your account is in no channels", which
        is a different and much more alarming claim than "not connected"."""
        async with client(app, factory) as http:
            answer = await http.get("/api/v1/dialogs", headers=auth)
        assert answer.status_code == 503

    async def test_a_disconnected_listener_is_also_a_503(self, app, factory, auth) -> None:
        app.state.listener = FakeListener(connected=False)
        try:
            async with client(app, factory) as http:
                answer = await http.get("/api/v1/dialogs", headers=auth)
        finally:
            del app.state.listener
        assert answer.status_code == 503


class TestAddChannel:
    async def test_it_watches_the_channel(self, app, factory, auth, session) -> None:
        app.state.listener = FakeListener([FakeEntity(333, "Gamma Calls", "gamma")])
        try:
            async with client(app, factory) as http:
                made = await http.post("/api/v1/channels", headers=auth, json={"tg_chat_id": 333})
                assert made.status_code == 201, made.text
                listed = (await http.get("/api/v1/channels", headers=auth)).json()
        finally:
            del app.state.listener

        assert made.json()["title"] == "Gamma Calls"
        assert 333 in [row["tg_chat_id"] for row in listed]

    async def test_the_title_comes_from_telegram_not_from_the_client(
        self, app, factory, auth
    ) -> None:
        """The id was read from `/dialogs`; between then and now the channel can
        have been renamed, left, or become something else entirely."""
        app.state.listener = FakeListener([FakeEntity(444, "The Real Name")])
        try:
            async with client(app, factory) as http:
                made = await http.post(
                    "/api/v1/channels",
                    headers=auth,
                    json={"tg_chat_id": 444, "title": "whatever the client said"},
                )
        finally:
            del app.state.listener

        assert made.json()["title"] == "The Real Name"

    async def test_adding_one_twice_is_refused_in_words(self, app, factory, auth) -> None:
        """A second "added" read as a second copy of the channel (2026-09-16)."""
        app.state.listener = FakeListener([FakeEntity(555, "Before")])
        try:
            async with client(app, factory) as http:
                first = await http.post("/api/v1/channels", headers=auth, json={"tg_chat_id": 555})
                second = await http.post(
                    "/api/v1/channels",
                    headers={**auth, "Accept-Language": "fa"},
                    json={"tg_chat_id": 555},
                )
                listed = (await http.get("/api/v1/channels", headers=auth)).json()
        finally:
            del app.state.listener

        assert first.status_code == 201
        assert second.status_code == 409
        assert "از قبل" in second.text
        rows = [row for row in listed if row["tg_chat_id"] == 555]
        assert len(rows) == 1, "a second add must not create a second row"

    async def test_a_channel_the_account_cannot_see_is_refused_with_words(
        self, app, factory, auth
    ) -> None:
        """Almost always one thing -- the account is not a member -- so that is
        what the message says, rather than a stack trace."""
        app.state.listener = FakeListener([])
        try:
            async with client(app, factory) as http:
                refused = await http.post(
                    "/api/v1/channels", headers=auth, json={"tg_chat_id": 666}
                )
        finally:
            del app.state.listener

        assert refused.status_code == 422
        assert "member" in refused.text

    async def test_a_channel_stored_in_the_other_spelling_is_not_added_twice(
        self, app, factory, auth, session, api_owner
    ) -> None:
        """The duplicate-row bug, which is worse than it sounds.

        Telegram names one channel two ways. A row written as `-1002221745662`
        was invisible to a lookup holding `2221745662`, so "add this channel"
        wrote a *second* row for the same channel -- two rows, two routes, and
        one signal traded twice. `src.ingestion.identity` exists to stop exactly
        this and the lookup was not using it.

        Real ids, not the short fixture ones: `channel_form` reconstructs the
        `-100` spelling, and it only round-trips on ids of the shape Telegram
        actually issues.
        """
        bare = 2221745662
        stored = Channel(
            owner_id=api_owner.id,
            tg_chat_id=-1002221745662,
            title="Stored In The Other Spelling",
            kind=ChannelKind.CHANNEL,
            language=Language.FA,
        )
        session.add(stored)
        await session.flush()

        app.state.listener = FakeListener([FakeEntity(bare, "Same Channel, Bare Id")])
        try:
            async with client(app, factory) as http:
                made = await http.post("/api/v1/channels", headers=auth, json={"tg_chat_id": bare})
                listed = (await http.get("/api/v1/channels", headers=auth)).json()
        finally:
            del app.state.listener

        assert made.status_code == 409
        same = [row for row in listed if bare_chat_id(row["tg_chat_id"]) == bare]
        assert len(same) == 1, f"one channel, one row -- got {len(same)}"
        assert same[0]["channel_id"] == stored.id


class TestOwnerDefaults:
    """The tail of every resolution chain, which had no endpoint at all.

    `routing row -> channel -> owner_defaults`. The columns have existed since
    the schema was written, and nothing in the Mini App could read or write
    them -- so "which account does a channel I just added actually trade on?"
    was answerable only from the database.
    """

    async def test_the_defaults_can_be_read(self, app, factory, auth, channel, account) -> None:
        async with client(app, factory) as http:
            found = await http.get("/api/v1/defaults", headers=auth)

        assert found.status_code == 200, found.text
        body = found.json()
        assert body["default_channel_mode"] == "monitoring"
        assert body["monitoring_account_id"] == account.id

    async def test_choosing_the_account_a_mode_routes_to(
        self, app, factory, auth, channel, account
    ) -> None:
        """The thing the owner actually came here to set."""
        async with client(app, factory) as http:
            written = await http.patch(
                "/api/v1/defaults",
                headers=auth,
                json={"default_channel_mode": "trading", "trading_account_id": account.id},
            )
            assert written.status_code == 200, written.text
            read_back = (await http.get("/api/v1/defaults", headers=auth)).json()

        assert read_back["default_channel_mode"] == "trading"
        assert read_back["trading_account_id"] == account.id
        assert read_back["monitoring_account_id"] == account.id, "an untouched field stays"

    async def test_null_unsets_an_account_and_absent_leaves_it(
        self, app, factory, auth, channel, account
    ) -> None:
        """Two different instructions that both arrive as a missing number
        unless `exclude_unset` keeps them apart."""
        async with client(app, factory) as http:
            await http.patch("/api/v1/defaults", headers=auth, json={"monitoring_account_id": None})
            cleared = (await http.get("/api/v1/defaults", headers=auth)).json()
            await http.patch(
                "/api/v1/defaults", headers=auth, json={"default_size_multiplier": "2"}
            )
            after = (await http.get("/api/v1/defaults", headers=auth)).json()

        assert cleared["monitoring_account_id"] is None
        assert after["monitoring_account_id"] is None, "absent must not resurrect it"
        assert Decimal(after["default_size_multiplier"]) == Decimal(2)

    async def test_a_multiplier_of_zero_is_refused_by_name(
        self, app, factory, auth, channel
    ) -> None:
        """A 422 naming the field, not a 500 naming `default_size_multiplier_positive`."""
        async with client(app, factory) as http:
            refused = await http.patch(
                "/api/v1/defaults", headers=auth, json={"default_size_multiplier": "0"}
            )
        assert refused.status_code == 422, refused.text

    async def test_changing_a_default_moves_every_channel_that_never_overrode_it(
        self, app, factory, auth, channel, account
    ) -> None:
        """The property the whole chain exists for.

        Nothing is copied onto a channel at insert time, so a channel storing
        NULL resolves down to here -- and changing the default changes it.
        """
        async with client(app, factory) as http:
            before = (await http.get("/api/v1/channels", headers=auth)).json()
            assert before[0]["mode"] is None, "the fixture channel inherits"
            assert before[0]["effective_mode"] == "monitoring"

            await http.patch(
                "/api/v1/defaults", headers=auth, json={"default_channel_mode": "trading"}
            )
            after = (await http.get("/api/v1/channels", headers=auth)).json()

        assert after[0]["mode"] is None, "still inheriting"
        assert after[0]["effective_mode"] == "trading", "and the inheritance moved"


class TestDeletingAChannel:
    async def test_the_channel_goes(self, app, factory, auth, channel) -> None:
        async with client(app, factory) as http:
            gone = await http.delete(f"/api/v1/channels/{channel.id}", headers=auth)
            assert gone.status_code == 204, gone.text
            listed = (await http.get("/api/v1/channels", headers=auth)).json()

        assert listed == []

    async def test_deleting_one_that_is_not_there_says_so(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            missing = await http.delete("/api/v1/channels/999999", headers=auth)
        assert missing.status_code == 404, missing.text

    async def test_it_is_audited_before_the_row_disappears(
        self, app, factory, auth, channel, session
    ) -> None:
        """Afterwards there is nothing left to read the title from, and "which
        channel was removed" is exactly what gets asked about a trade that no
        longer names one."""
        from sqlalchemy import select

        from src.db.models.ops import AuditLog

        channel_id = int(channel.id)
        async with client(app, factory) as http:
            assert (
                await http.delete(f"/api/v1/channels/{channel_id}", headers=auth)
            ).status_code == 204

        rows = (
            (await session.execute(select(AuditLog).where(AuditLog.action == "channel.deleted")))
            .scalars()
            .all()
        )
        assert len(rows) == 1
        assert rows[0].entity_id == channel_id
        assert "سیگنال" in str(rows[0].before.get("title", ""))


class TestPerChannelRules:
    """A channel that wants its own gates rather than the owner's defaults."""

    @pytest_asyncio.fixture
    async def profile(self, session: AsyncSession, api_owner: Owner):
        from src.db.models.risk_profile import RiskProfile
        from src.domain.enums import EntryOrderType

        row = RiskProfile(
            owner_id=api_owner.id,
            name="default",
            is_default=True,
            risk_value=Decimal(1),
            tp_count=3,
            tp_shares=[Decimal(50), Decimal(30), Decimal(20)],
            max_entries=1,
            entry_allocation=[Decimal(100)],
            order_type=EntryOrderType.MARKET,
            max_leverage=20,
            max_open_positions=5,
            daily_sl_limit=3,
        )
        session.add(row)
        await session.flush()
        return row

    async def test_it_clones_what_the_channel_already_followed(
        self, app, factory, auth, channel, profile
    ) -> None:
        """Opening on a blank profile would make one tap change every rule at
        once, which is the opposite of what "use separate settings" means."""
        async with client(app, factory) as http:
            await http.patch(
                f"/api/v1/risk-profiles/{profile.id}", headers=auth, json={"max_leverage": 7}
            )
            made = await http.post(f"/api/v1/channels/{channel.id}/risk-profile", headers=auth)

        assert made.status_code == 201, made.text
        assert made.json()["max_leverage"] == 7, "it starts from what was in force"
        assert made.json()["profile_id"] != profile.id
        assert made.json()["is_default"] is False

    async def test_the_channel_then_points_at_it(
        self, app, factory, auth, channel, profile
    ) -> None:
        async with client(app, factory) as http:
            made = (
                await http.post(f"/api/v1/channels/{channel.id}/risk-profile", headers=auth)
            ).json()
            listed = (await http.get("/api/v1/channels", headers=auth)).json()

        assert listed[0]["risk_profile_id"] == made["profile_id"]

    async def test_asking_twice_does_not_make_two(
        self, app, factory, auth, channel, profile
    ) -> None:
        """A second tap on a slow connection must not leave the owner with two
        profiles and no way to tell which one is live."""
        async with client(app, factory) as http:
            first = (
                await http.post(f"/api/v1/channels/{channel.id}/risk-profile", headers=auth)
            ).json()
            second = (
                await http.post(f"/api/v1/channels/{channel.id}/risk-profile", headers=auth)
            ).json()
            profiles = (await http.get("/api/v1/risk-profiles", headers=auth)).json()

        assert first["profile_id"] == second["profile_id"]
        assert len([p for p in profiles if not p["is_default"]]) == 1

    async def test_going_back_to_the_defaults_keeps_the_edits(
        self, app, factory, auth, channel, profile
    ) -> None:
        """Toggling away and back must restore what the owner set, not discard
        it -- so the row is left behind rather than deleted."""
        async with client(app, factory) as http:
            made = (
                await http.post(f"/api/v1/channels/{channel.id}/risk-profile", headers=auth)
            ).json()
            await http.patch(
                f"/api/v1/risk-profiles/{made['profile_id']}",
                headers=auth,
                json={"max_leverage": 3},
            )
            await http.patch(
                f"/api/v1/channels/{channel.id}", headers=auth, json={"risk_profile_id": None}
            )
            back = (
                await http.post(f"/api/v1/channels/{channel.id}/risk-profile", headers=auth)
            ).json()

        assert back["profile_id"] == made["profile_id"]
        assert back["max_leverage"] == 3, "the owner's edits survived the round trip"
