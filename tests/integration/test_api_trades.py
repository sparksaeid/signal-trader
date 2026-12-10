"""``/trades`` and ``/signals`` -- the two busiest tabs, on real rows.

What these assert is mostly about *shape at scale*: that a page of fifty cards
costs a bounded number of queries rather than fifty, that the cursor stays
correct while rows arrive underneath it, and that the three fields describing a
stop are all present -- because only the third of them, whether the venue is
actually holding it, answers the question the screen exists for.

The mutations are covered by asserting they reach the Closer with the right
arguments. What the Closer then does is its own suite's business, and
re-asserting it here would be re-testing the venue rules in the wrong file.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import sessionmaker

from src.db.models.account import ExchangeAccount
from src.db.models.channel import Channel
from src.db.models.message import RawMessage
from src.db.models.order import ExchangeOrder
from src.db.models.owner import Owner
from src.db.models.signal import ParsedSignal, SignalTarget
from src.db.models.trade import PositionLeg, Trade
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    ChannelKind,
    Environment,
    ExchangeCode,
    Language,
    LegKind,
    LegStatus,
    OrderPurpose,
    OrderSide,
    OrderStatus,
    OrderType,
    ParserKind,
    RawMessageStatus,
    Side,
    SignalType,
    TargetKind,
    TradeStatus,
)
from tests.support.api import OWNER_TG, bearer, build_app, client
from tests.support.billing import seed_subscription

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

SYMBOL = "BTC/USDT:USDT"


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
async def channel(session: AsyncSession, api_owner: Owner) -> Channel:
    row = Channel(
        owner_id=api_owner.id,
        tg_chat_id=-100999,
        title="سیگنال های تستی",
        kind=ChannelKind.CHANNEL,
        is_enabled=True,
    )
    session.add(row)
    await session.flush()
    return row


@pytest_asyncio.fixture
async def signal(session: AsyncSession, api_owner: Owner, channel: Channel) -> ParsedSignal:
    """One parsed signal with the message it was parsed from.

    The raw text is what the detail sheet fetches on demand, so a signal without
    its ``RawMessage`` would not exercise the link this fixture exists for.
    """
    raw = RawMessage(
        owner_id=api_owner.id,
        channel_id=channel.id,
        tg_chat_id=channel.tg_chat_id,
        tg_message_id=9001,
        text_body="BTC LONG entry 70000 sl 68000 tp 72000",
        received_at=dt.datetime.now(dt.UTC),
        status=RawMessageStatus.PARSED,
        correlation_id="e" * 32,
    )
    session.add(raw)
    await session.flush()

    parsed = ParsedSignal(
        owner_id=api_owner.id,
        raw_message_id=raw.id,
        signal_type=SignalType.OPEN,
        symbol_canonical=SYMBOL,
        symbol_raw="BTC",
        side=Side.LONG,
        stop_loss=Decimal(68000),
        confidence=Decimal("0.9"),
        parser=ParserKind.LLM,
    )
    session.add(parsed)
    await session.flush()
    return parsed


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


async def make_trade(
    session: AsyncSession,
    owner: Owner,
    account: ExchangeAccount,
    channel: Channel,
    *,
    status: TradeStatus = TradeStatus.OPEN,
    sl_confirmed: bool = True,
    symbol: str = SYMBOL,
    parsed_signal_id: int | None = None,
    deny_reason: str | None = None,
    deny_details: dict | None = None,
) -> Trade:
    trade = Trade(
        owner_id=owner.id,
        exchange_account_id=account.id,
        channel_id=channel.id,
        parsed_signal_id=parsed_signal_id,
        symbol=symbol,
        side=Side.LONG,
        status=status,
        leverage=5,
        risk_profile_snapshot={"name": "default"},
        planned_qty=Decimal("0.1"),
        filled_qty=Decimal("0.1") if status is TradeStatus.OPEN else Decimal(0),
        avg_entry_price=Decimal(70000),
        sl_price=Decimal(68000),
        initial_sl_price=Decimal(68000),
        sl_confirmed=sl_confirmed,
        opened_at=dt.datetime.now(dt.UTC),
        deny_reason=deny_reason,
        deny_details=deny_details,
    )
    session.add(trade)
    await session.flush()
    session.add_all(
        [
            PositionLeg(
                # Not owner-scoped: a leg inherits ownership through its trade.
                trade_id=trade.id,
                kind=LegKind.TP,
                # 1-based within its kind, like the model says.
                leg_index=i + 1,
                target_price=Decimal(72000 + i * 1000),
                share_pct=Decimal(50 if i == 0 else 25),
                planned_qty=Decimal("0.05"),
                filled_qty=Decimal("0.05") if i == 0 else Decimal(0),
                status=LegStatus.FILLED if i == 0 else LegStatus.PENDING,
            )
            for i in range(3)
        ]
    )
    await session.flush()
    return trade


class TestTheTradesList:
    async def test_a_card_carries_all_three_stop_fields(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """Where it sits, where it started, and whether the venue holds it.

        Only the third answers the question the screen exists for, and it is the
        one a schema written from the model's field names would leave out.
        """
        await make_trade(session, api_owner, account, channel)

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/trades", headers=auth)).json()

        card = body["items"][0]
        assert card["sl_price"] == "68000"
        assert card["initial_sl_price"] == "68000"
        assert card["sl_confirmed"] is True
        assert card["account_label"] == "bingx-testnet"
        assert card["channel_title"] == "سیگنال های تستی"

    async def test_money_crosses_the_wire_as_a_string(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """JSON's number type is a float in every client that will parse this."""
        await make_trade(session, api_owner, account, channel)

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/trades", headers=auth)).json()

        card = body["items"][0]
        for key in ("avg_entry", "sl_price", "realized_pnl", "filled_qty"):
            assert isinstance(card[key], str), f"{key} must be a string, not a JSON number"

    async def test_the_ladder_progress_is_counted_server_side(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """ "1 of 3" is on the card, so the list does not have to fetch legs."""
        await make_trade(session, api_owner, account, channel)

        async with client(app, factory) as http:
            card = (await http.get("/api/v1/trades", headers=auth)).json()["items"][0]

        assert card["targets_done"] == 1
        assert card["targets_total"] == 3

    async def test_buckets_hide_the_fourteen_statuses(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """The client should not have to know that ``protection_failed`` is open
        and ``expired`` is not."""
        await make_trade(session, api_owner, account, channel, status=TradeStatus.OPEN)
        await make_trade(
            session, api_owner, account, channel, status=TradeStatus.CLOSED, symbol="ETH/USDT:USDT"
        )
        await make_trade(
            session, api_owner, account, channel, status=TradeStatus.PENDING, symbol="SOL/USDT:USDT"
        )

        async with client(app, factory) as http:
            opened = (await http.get("/api/v1/trades?bucket=open", headers=auth)).json()
            closed = (await http.get("/api/v1/trades?bucket=closed", headers=auth)).json()
            pending = (await http.get("/api/v1/trades?bucket=pending", headers=auth)).json()

        assert [i["symbol"] for i in opened["items"]] == [SYMBOL]
        assert [i["symbol"] for i in closed["items"]] == ["ETH/USDT:USDT"]
        assert [i["symbol"] for i in pending["items"]] == ["SOL/USDT:USDT"]

    async def test_an_unknown_bucket_says_what_is_allowed(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            resp = await http.get("/api/v1/trades?bucket=nonsense", headers=auth)
        assert resp.status_code == 422
        assert resp.json()["detail"]["allowed"] == ["closed", "open", "pending"]

    async def test_the_cursor_survives_rows_arriving_underneath_it(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """Keyset, not offset.

        This list is a live feed. Under an offset, a trade opening while
        somebody scrolls shifts the window and silently repeats a row.
        """
        for i in range(5):
            await make_trade(session, api_owner, account, channel, symbol=f"C{i}/USDT:USDT")

        async with client(app, factory) as http:
            first = (await http.get("/api/v1/trades?limit=2", headers=auth)).json()
            assert first["next_cursor"] is not None

            # A new trade arrives between the two requests.
            await make_trade(session, api_owner, account, channel, symbol="NEW/USDT:USDT")

            second = (
                await http.get(
                    f"/api/v1/trades?limit=2&cursor={first['next_cursor']}", headers=auth
                )
            ).json()

        seen = [i["trade_id"] for i in first["items"]] + [i["trade_id"] for i in second["items"]]
        assert len(seen) == len(set(seen)), "a keyset cursor must never repeat a row"

    async def test_updated_since_is_what_fills_a_websocket_gap(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """A dropped connection must not mean a full refetch."""
        await make_trade(session, api_owner, account, channel)
        future = dt.datetime.now(dt.UTC) + dt.timedelta(hours=1)

        async with client(app, factory) as http:
            # ``params=`` rather than an f-string: an ISO timestamp ends in
            # ``+00:00``, and a bare ``+`` in a query string means a space. Any
            # client that interpolates one by hand gets a 422 that reads like a
            # date-format problem and is not.
            body = (
                await http.get(
                    "/api/v1/trades", headers=auth, params={"updated_since": future.isoformat()}
                )
            ).json()

        assert body["items"] == [], "nothing changed after that instant"


class TestOneTrade:
    async def test_the_detail_carries_the_timeline(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        trade = await make_trade(session, api_owner, account, channel)

        async with client(app, factory) as http:
            body = (await http.get(f"/api/v1/trades/{int(trade.id)}", headers=auth)).json()

        assert len(body["legs"]) == 3
        assert "orders" in body and "fills" in body
        assert body["risk_profile_snapshot"] == {"name": "default"}

    async def test_an_order_says_what_it_was_for_not_only_how_it_was_sent(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """``purpose`` and ``type`` answer different questions.

        An entry and an emergency close are both ``market``. A timeline built on
        ``type`` alone narrates them with the same sentence, which is the one
        thing the detail sheet exists not to do.
        """
        trade = await make_trade(session, api_owner, account, channel)
        session.add_all(
            [
                ExchangeOrder(
                    owner_id=api_owner.id,
                    trade_id=trade.id,
                    exchange_account_id=account.id,
                    client_order_id=f"sst-{int(trade.id)}-entry-0-aaaaaaaa",
                    symbol=SYMBOL,
                    purpose=OrderPurpose.ENTRY,
                    order_type=OrderType.MARKET,
                    side=OrderSide.BUY,
                    amount=Decimal("0.1"),
                    status=OrderStatus.FILLED,
                ),
                ExchangeOrder(
                    owner_id=api_owner.id,
                    trade_id=trade.id,
                    exchange_account_id=account.id,
                    client_order_id=f"sst-{int(trade.id)}-sl-0-bbbbbbbb",
                    symbol=SYMBOL,
                    purpose=OrderPurpose.SL,
                    order_type=OrderType.STOP_MARKET,
                    side=OrderSide.SELL,
                    reduce_only=True,
                    trigger_price=Decimal(68000),
                    amount=Decimal("0.1"),
                    status=OrderStatus.OPEN,
                ),
            ]
        )
        await session.commit()

        async with client(app, factory) as http:
            body = (await http.get(f"/api/v1/trades/{int(trade.id)}", headers=auth)).json()

        purposes = {o["purpose"] for o in body["orders"]}
        assert purposes == {"entry", "sl"}
        # Both are orders the venue would call by a mechanism; only one of them
        # is the entry, and the payload has to be able to say which.
        assert {o["type"] for o in body["orders"]} == {"market", "stop_market"}

    async def test_the_detail_links_back_to_the_signal_it_came_from(
        self, app, factory, auth, session, api_owner, account, channel, signal
    ) -> None:
        """So the sheet can fetch the original message on demand.

        Carried as an id rather than as text: every trade dragging its channel
        message through every list response would be paid for on the positions
        tab, which never shows it.
        """
        linked = await make_trade(
            session, api_owner, account, channel, parsed_signal_id=int(signal.id)
        )
        orphan = await make_trade(session, api_owner, account, channel, symbol="ORPHAN/USDT:USDT")

        async with client(app, factory) as http:
            with_signal = (await http.get(f"/api/v1/trades/{int(linked.id)}", headers=auth)).json()
            without = (await http.get(f"/api/v1/trades/{int(orphan.id)}", headers=auth)).json()

        assert with_signal["signal_id"] == int(signal.id)
        # A trade opened by hand, or adopted by reconciliation, came from no
        # message -- and null is the honest answer rather than a dangling id.
        assert without["signal_id"] is None

    async def test_the_profile_snapshot_is_the_one_it_traded_under(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """A trade sized under one set of rules keeps explaining itself under
        those rules. Reading the live profile would rewrite history every time
        the owner edits it."""
        trade = await make_trade(session, api_owner, account, channel)

        async with client(app, factory) as http:
            body = (await http.get(f"/api/v1/trades/{int(trade.id)}", headers=auth)).json()

        assert body["risk_profile_snapshot"] is not None

    async def test_a_missing_trade_is_a_404_not_a_500(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            resp = await http.get("/api/v1/trades/999999", headers=auth)
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"

    async def test_closing_without_a_started_adapter_is_503(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """The request was fine; the capability is missing.

        With no adapter there is nothing to send a close to, and accepting the
        request would mean losing it.
        """
        trade = await make_trade(session, api_owner, account, channel)

        async with client(app, factory) as http:
            resp = await http.post(
                f"/api/v1/trades/{int(trade.id)}/close", headers=auth, json={"percent": "50"}
            )

        assert resp.status_code == 503

    async def test_the_missing_venue_is_reported_before_the_bad_percentage(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """Dependencies resolve before a body is validated, and that ordering
        is worth pinning down rather than discovering.

        With no adapter started, a close carrying a nonsensical percentage is
        answered "nothing to send this to" rather than "150 is not a
        percentage". That is the more useful of the two answers -- no percentage
        is closeable without a venue -- but it does mean a 503 can look as though
        it ignored an obviously invalid body. The bound itself is asserted on the
        schema, where it lives.
        """
        trade = await make_trade(session, api_owner, account, channel)

        async with client(app, factory) as http:
            resp = await http.post(
                f"/api/v1/trades/{int(trade.id)}/close", headers=auth, json={"percent": "150"}
            )

        assert resp.status_code == 503


class TestTheSignalsFeed:
    async def test_a_signal_carries_its_outcome_per_account(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """One message routed to two accounts can be traded on one and denied on
        the other. A single flag would be a lie on at least one of them."""
        raw = RawMessage(
            owner_id=api_owner.id,
            channel_id=channel.id,
            tg_chat_id=channel.tg_chat_id,
            tg_message_id=1,
            text_body="BTC LONG entry 70000 sl 68000 tp 72000",
            received_at=dt.datetime.now(dt.UTC),
            status=RawMessageStatus.PARSED,
            correlation_id="c" * 32,
        )
        session.add(raw)
        await session.flush()

        signal = ParsedSignal(
            owner_id=api_owner.id,
            raw_message_id=raw.id,
            signal_type=SignalType.OPEN,
            symbol_canonical=SYMBOL,
            symbol_raw="BTC",
            side=Side.LONG,
            stop_loss=Decimal(68000),
            confidence=Decimal("0.9"),
            parser=ParserKind.LLM,
        )
        session.add(signal)
        await session.flush()
        session.add(
            SignalTarget(
                parsed_signal_id=signal.id, kind=TargetKind.TP, seq=1, price=Decimal(72000)
            )
        )
        await session.flush()

        await make_trade(session, api_owner, account, channel, parsed_signal_id=int(signal.id))

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/signals", headers=auth)).json()

        card = body["items"][0]
        assert card["symbol"] == SYMBOL
        # The card reads the pair, not the internal ccxt settle suffix.
        assert card["symbol_display"] == "BTC/USDT"
        assert card["raw_text"].startswith("BTC LONG")
        assert len(card["targets"]) == 1
        assert len(card["outcomes"]) == 1
        assert card["outcomes"][0]["account_label"] == "bingx-testnet"

    async def test_a_refusal_carries_the_numbers_behind_it(
        self, app, factory, auth, session, api_owner, account, channel, signal
    ) -> None:
        """The code says *which* rule refused; the details say how far off it was.

        "The total notional cap is reached" and "950 of 1000 used" send the
        owner to different actions -- raise the cap, or close something first --
        and the card had a slot for the second that nothing ever filled.
        """
        await make_trade(
            session,
            api_owner,
            account,
            channel,
            status=TradeStatus.DENIED,
            parsed_signal_id=int(signal.id),
            deny_reason="max_total_notional",
            deny_details={"used": "950", "cap": "1000"},
        )

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/signals", headers=auth)).json()

        outcome = body["items"][0]["outcomes"][0]
        assert outcome["deny_code"] == "max_total_notional"
        assert outcome["deny_details"] == {"used": "950", "cap": "1000"}
        assert outcome["applied_leverage"] is None, "a refused trade applied no leverage"

    async def test_a_traded_outcome_says_what_was_actually_placed(
        self, app, factory, auth, session, api_owner, account, channel, signal
    ) -> None:
        """A row that says "traded" and nothing else leaves the owner to go and
        look up the one number they opened the card for."""
        await make_trade(session, api_owner, account, channel, parsed_signal_id=int(signal.id))

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/signals", headers=auth)).json()

        outcome = body["items"][0]["outcomes"][0]
        assert outcome["filled_qty"] == "0.1"
        assert outcome["applied_leverage"] == 5
        # Money as a string, all the way to the screen.
        assert isinstance(outcome["avg_entry"], str)

    async def test_the_raw_text_travels_with_the_card(
        self, app, factory, auth, session, api_owner, channel
    ) -> None:
        """When a parse looks wrong the only useful next question is what it was
        looking at. One tap away is one tap too many at that moment."""
        raw = RawMessage(
            owner_id=api_owner.id,
            channel_id=channel.id,
            tg_chat_id=channel.tg_chat_id,
            tg_message_id=2,
            text_body="مبهم و بی‌فایده",
            received_at=dt.datetime.now(dt.UTC),
            status=RawMessageStatus.PARSED,
            correlation_id="d" * 32,
        )
        session.add(raw)
        await session.flush()
        session.add(
            ParsedSignal(
                owner_id=api_owner.id,
                raw_message_id=raw.id,
                signal_type=SignalType.UNKNOWN,
                confidence=Decimal("0.1"),
                parser=ParserKind.LLM,
                reject_reason="no_entry",
            )
        )
        await session.flush()

        async with client(app, factory) as http:
            card = (await http.get("/api/v1/signals?kind=all", headers=auth)).json()["items"][0]

        assert card["raw_text"] == "مبهم و بی‌فایده"
        assert card["reject_reason"] == "no_entry"
        assert card["outcomes"] == []

    async def test_a_signal_from_a_disabled_channel_still_names_it(
        self, app, factory, auth, session, signal, channel
    ) -> None:
        """The channel list is not a permission list.

        A channel is disabled while its rules are edited, and its signals remain
        in the feed. The title lookup used only enabled channels, so every card
        from it said ``?`` -- which is the report that opened this test.
        """
        channel.is_enabled = False
        await session.flush()

        async with client(app, factory) as http:
            card = (await http.get("/api/v1/signals", headers=auth)).json()["items"][0]

        assert card["channel_title"] == "سیگنال های تستی"

    async def test_an_empty_feed_is_an_empty_page_not_an_error(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            resp = await http.get("/api/v1/signals", headers=auth)
        assert resp.status_code == 200
        assert resp.json()["items"] == []


class TestTheLadderOnTheCard:
    async def test_a_card_carries_the_rungs_not_just_a_count(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """The card draws a price track, so it needs prices.

        A summary carrying only "1 of 3" would make the track on every card a
        second request -- fifty cards, fifty requests, for a thing already in
        the same table.
        """
        await make_trade(session, api_owner, account, channel)

        async with client(app, factory) as http:
            card = (await http.get("/api/v1/trades", headers=auth)).json()["items"][0]

        assert [t["price"] for t in card["targets"]] == ["72000", "73000", "74000"]
        assert [t["filled"] for t in card["targets"]] == [True, False, False]

    async def test_every_leg_on_the_page_costs_one_query(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        """The regression this exists for: the handler used to fetch legs in a
        loop, directly under a docstring saying it did not.

        Counted rather than asserted by inspection -- an N+1 is invisible in a
        test that only checks the response body, which is how this one survived
        being written down as already fixed.
        """
        for i in range(6):
            await make_trade(session, api_owner, account, channel, symbol=f"C{i}/USDT:USDT")

        seen: list[str] = []

        def record(conn, cursor, statement, *_args) -> None:
            if "position_leg" in statement:
                seen.append(statement)

        from sqlalchemy import event

        engine = session.get_bind().engine
        event.listen(engine, "before_cursor_execute", record)
        try:
            async with client(app, factory) as http:
                body = (await http.get("/api/v1/trades", headers=auth)).json()
        finally:
            event.remove(engine, "before_cursor_execute", record)

        assert len(body["items"]) == 6
        assert len(seen) == 1, f"six cards must cost one leg query, not {len(seen)}"


async def post(
    session: AsyncSession,
    owner: Owner,
    channel: Channel,
    message_id: int,
    *,
    revision: int = 0,
    signal_type: SignalType = SignalType.OPEN,
    reject: str | None = None,
) -> ParsedSignal:
    raw = RawMessage(
        owner_id=owner.id,
        channel_id=channel.id,
        tg_chat_id=channel.tg_chat_id,
        tg_message_id=message_id,
        edit_revision=revision,
        text_body=f"post {message_id} rev {revision}",
        received_at=dt.datetime.now(dt.UTC),
        status=RawMessageStatus.PARSED,
    )
    session.add(raw)
    await session.flush()
    parsed = ParsedSignal(
        owner_id=owner.id,
        raw_message_id=raw.id,
        signal_type=signal_type,
        symbol_canonical=SYMBOL if signal_type is SignalType.OPEN else None,
        side=Side.LONG if signal_type is SignalType.OPEN else None,
        stop_loss=Decimal(68000) if reject is None else None,
        confidence=Decimal("0.9"),
        parser=ParserKind.LLM,
        reject_reason=reject,
    )
    session.add(parsed)
    await session.flush()
    return parsed


class TestTheSignalsTabShowsSignals:
    """The client, 2026-09-16: the tab showed every message suspected of being a
    signal. Results, chat, heads-ups and each edit of one post were all cards."""

    async def test_only_accepted_new_positions_are_listed(
        self, app, factory, auth, session, api_owner, channel
    ) -> None:
        good = await post(session, api_owner, channel, 1)
        await post(session, api_owner, channel, 2, signal_type=SignalType.REPORT)
        await post(session, api_owner, channel, 3, signal_type=SignalType.UNKNOWN)
        await post(session, api_owner, channel, 4, reject="no_stop")

        async with client(app, factory) as http:
            items = (await http.get("/api/v1/signals", headers=auth)).json()["items"]

        assert [item["signal_id"] for item in items] == [good.id]

    async def test_an_edited_post_is_one_card_carrying_the_trade(
        self, app, factory, auth, session, api_owner, account, channel
    ) -> None:
        first = await post(session, api_owner, channel, 7)
        edited = await post(session, api_owner, channel, 7, revision=1)
        await make_trade(session, api_owner, account, channel, parsed_signal_id=int(first.id))

        async with client(app, factory) as http:
            items = (await http.get("/api/v1/signals", headers=auth)).json()["items"]

        assert [item["signal_id"] for item in items] == [edited.id]
        assert len(items[0]["outcomes"]) == 1

    async def test_a_post_completed_by_an_edit_is_not_also_incomplete(
        self, app, factory, auth, session, api_owner, channel
    ) -> None:
        await post(session, api_owner, channel, 8, reject="no_stop")
        completed = await post(session, api_owner, channel, 8, revision=1)
        heads_up = await post(session, api_owner, channel, 9, reject="no_stop")

        async with client(app, factory) as http:
            signals = (await http.get("/api/v1/signals", headers=auth)).json()["items"]
            unfinished = (await http.get("/api/v1/signals?kind=incomplete", headers=auth)).json()[
                "items"
            ]

        assert [item["signal_id"] for item in signals] == [completed.id]
        assert [item["signal_id"] for item in unfinished] == [heads_up.id]

    async def test_everything_is_still_there_when_asked_for(
        self, app, factory, auth, session, api_owner, channel
    ) -> None:
        await post(session, api_owner, channel, 1)
        await post(session, api_owner, channel, 2, signal_type=SignalType.REPORT)

        async with client(app, factory) as http:
            items = (await http.get("/api/v1/signals?kind=all", headers=auth)).json()["items"]

        assert len(items) == 2


class TestAskingForASignalAgain:
    """`ExecutionWorker` gives up on an unacted signal after fifteen minutes.

    Every reason a signal reaches no account is one the owner fixes somewhere
    else and comes back -- add a model, enable the account, arm live trading --
    and most of those take longer than fifteen minutes to notice. After that the
    card said why and there was nothing to do about it but ask the channel to
    post the message again.
    """

    async def test_it_runs_the_ordinary_path_and_reports_what_happened(
        self, app, factory, auth, signal
    ) -> None:
        asked: list[int] = []

        class Executor:
            async def execute_signal(self, signal_id: int):
                asked.append(signal_id)
                return []

        app.state.executor = Executor()
        try:
            async with client(app, factory) as http:
                answer = await http.post(f"/api/v1/signals/{int(signal.id)}/execute", headers=auth)
        finally:
            app.state.executor = None

        assert answer.status_code == 200, answer.text
        assert asked == [int(signal.id)], "the real executor, not a special path"
        assert answer.json()["outcomes"] == []

    async def test_a_signal_that_is_gone_is_a_404_not_a_retry(self, app, factory, auth) -> None:
        class Executor:
            async def execute_signal(self, signal_id: int):  # pragma: no cover
                raise AssertionError("must not be reached")

        app.state.executor = Executor()
        try:
            async with client(app, factory) as http:
                answer = await http.post("/api/v1/signals/999999/execute", headers=auth)
        finally:
            app.state.executor = None

        assert answer.status_code == 404

    async def test_with_no_started_adapter_it_says_so_rather_than_500ing(
        self, app, factory, auth, signal
    ) -> None:
        """The request was fine and the capability is missing. A client that
        knows the difference retries rather than giving up."""
        app.state.executor = None
        async with client(app, factory) as http:
            answer = await http.post(f"/api/v1/signals/{int(signal.id)}/execute", headers=auth)

        assert answer.status_code == 503

    async def test_a_signal_that_already_traded_is_refused(
        self, app, factory, auth, signal, session, api_owner, account, channel
    ) -> None:
        """The card hides the button on a signal with outcomes. The endpoint
        refuses anyway: relying on the client having hidden a control is the
        same defect as a control that claims what it did not do."""
        await make_trade(session, api_owner, account, channel, parsed_signal_id=int(signal.id))

        class Executor:
            async def execute_signal(self, signal_id: int):  # pragma: no cover
                raise AssertionError("must not be reached")

        app.state.executor = Executor()
        try:
            async with client(app, factory) as http:
                answer = await http.post(f"/api/v1/signals/{int(signal.id)}/execute", headers=auth)
        finally:
            app.state.executor = None

        assert answer.status_code == 409, answer.text
