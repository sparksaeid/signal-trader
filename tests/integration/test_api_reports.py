"""``/reports`` -- the numbers, and the two that are easy to get subtly wrong.

Drawdown is peak-to-trough on the *running* total, not the largest single loss.
Those coincide often enough that a wrong implementation passes casual
inspection, so the fixture here is built so they differ.

R is the other. A win of 40 on a trade that risked 20 and a win of 40 on one
that risked 200 are not the same event; dollars say they are and R says they are
not, which is why ``planned_risk_usd`` was recorded at sizing time.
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
from src.db.models.owner import Owner
from src.db.models.trade import Trade
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import (
    ChannelKind,
    Environment,
    ExchangeCode,
    Language,
    Side,
    TradeStatus,
)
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
async def world(session: AsyncSession, api_owner: Owner):
    account = ExchangeAccount(
        owner_id=api_owner.id,
        label="bingx-testnet",
        exchange_code=ExchangeCode.BINGX,
        environment=Environment.TESTNET,
        is_enabled=True,
        priority=1,
        default_leverage=5,
    )
    channel = Channel(
        owner_id=api_owner.id,
        tg_chat_id=-100555,
        title="کانال تست",
        kind=ChannelKind.CHANNEL,
        is_enabled=True,
    )
    session.add_all([account, channel])
    await session.flush()
    return account, channel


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


async def closed_trade(
    session: AsyncSession,
    owner: Owner,
    account: ExchangeAccount,
    channel: Channel,
    *,
    pnl: str,
    risk: str = "20",
    fees: str = "1",
    minutes_ago: int = 60,
    symbol: str = "BTC/USDT:USDT",
) -> Trade:
    trade = Trade(
        owner_id=owner.id,
        exchange_account_id=account.id,
        channel_id=channel.id,
        symbol=symbol,
        side=Side.LONG,
        status=TradeStatus.CLOSED,
        leverage=5,
        risk_profile_snapshot={},
        planned_risk_usd=Decimal(risk),
        realized_pnl=Decimal(pnl),
        fees_paid=Decimal(fees),
        closed_at=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes_ago),
    )
    session.add(trade)
    await session.flush()
    return trade


class TestTheNumbers:
    async def test_it_counts_wins_losses_and_the_net(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        account, channel = world
        for pnl in ("100", "-40", "60"):
            await closed_trade(session, api_owner, account, channel, pnl=pnl)

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()

        assert body["trades"] == 3
        assert body["wins"] == 2
        assert body["losses"] == 1
        assert body["realized_pnl"] == "120"
        assert body["fees"] == "3"
        assert body["net"] == "117", "net is after fees -- what is in the account"

    async def test_drawdown_is_peak_to_trough_not_the_biggest_loss(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        """Built so the two answers differ.

        Curve: +100, +150, +110, +60, +200. The deepest peak-to-trough is
        150 -> 60, which is 90. The largest single loss is 50. A wrong
        implementation returns 50 and looks plausible.
        """
        account, channel = world
        for i, pnl in enumerate(("100", "50", "-40", "-50", "140")):
            await closed_trade(
                session, api_owner, account, channel, pnl=pnl, fees="0", minutes_ago=100 - i
            )

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()

        assert body["max_drawdown"] == "90"
        assert body["worst"] == "-50", "and the largest single loss is reported too"

    async def test_r_makes_two_different_trades_comparable(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        """40 on a 20 risk is 2R. 40 on a 200 risk is 0.2R. In dollars they
        are identical, and that is the thing R exists to stop."""
        account, channel = world
        await closed_trade(session, api_owner, account, channel, pnl="40", risk="20", fees="0")
        await closed_trade(session, api_owner, account, channel, pnl="40", risk="200", fees="0")

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()

        assert Decimal(body["avg_r"]) == Decimal("1.1"), "(2 + 0.2) / 2"

    async def test_avg_r_is_null_rather_than_zero_when_nothing_recorded_a_risk(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        """ "No data" and "broke even" are different, and a zero reads as the
        second."""
        account, channel = world
        trade = await closed_trade(session, api_owner, account, channel, pnl="10")
        trade.planned_risk_usd = None
        await session.flush()

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()

        assert body["avg_r"] is None

    async def test_the_equity_curve_is_cumulative_and_points_at_its_trades(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        account, channel = world
        for i, pnl in enumerate(("10", "20", "-5")):
            await closed_trade(
                session, api_owner, account, channel, pnl=pnl, fees="0", minutes_ago=50 - i
            )

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()

        assert [p["equity"] for p in body["equity"]] == ["10", "30", "25"]
        assert all(p["trade_id"] for p in body["equity"]), "a point can open its trade"

    async def test_each_trade_the_curve_and_the_extremes_are_after_fees(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        """The header was after fees and everything under it was not.

        On the client's demo account the report said +35.39, over a curve that
        ended at +35.39, while two trades had paid 50.15 in fees and the account
        was 14.76 down.
        """
        account, channel = world
        await closed_trade(session, api_owner, account, channel, pnl="10", fees="3", minutes_ago=50)
        await closed_trade(session, api_owner, account, channel, pnl="2", fees="3", minutes_ago=40)

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()

        assert body["net"] == "6"
        assert [row["net"] for row in body["closed"]] == ["7", "-1"]
        assert [p["equity"] for p in body["equity"]] == ["7", "6"], "ends where net ends"
        assert (body["best"], body["worst"]) == ("7", "-1")
        assert body["wins"] == 1, "a profit the fees ate is not a win"
        assert Decimal(body["closed"][0]["r"]) == Decimal("0.35"), "7 on a risk of 20"

    async def test_the_best_trade_is_one_that_happened_when_every_trade_lost(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        """It started from zero, so two losing trades had a best of 0.00."""
        account, channel = world
        for i, pnl in enumerate(("-10", "-30")):
            await closed_trade(
                session, api_owner, account, channel, pnl=pnl, fees="0", minutes_ago=50 - i
            )

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()

        assert (body["best"], body["worst"]) == ("-10", "-30")

    async def test_an_open_trade_is_not_in_the_report(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        """Realized only. An open position's profit is a mark price, which
        changes while the report is being read."""
        account, channel = world
        trade = await closed_trade(session, api_owner, account, channel, pnl="500")
        trade.status = TradeStatus.OPEN
        trade.closed_at = None
        await session.flush()

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()

        assert body["trades"] == 0
        assert body["realized_pnl"] == "0"


class TestBreakdowns:
    async def test_it_groups_by_symbol_and_sorts_by_result(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        account, channel = world
        await closed_trade(session, api_owner, account, channel, pnl="10", symbol="ETH/USDT:USDT")
        await closed_trade(session, api_owner, account, channel, pnl="90", symbol="BTC/USDT:USDT")

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()

        assert [s["label"] for s in body["by_symbol"]] == ["BTC/USDT:USDT", "ETH/USDT:USDT"]

    async def test_the_channel_breakdown_names_the_channel(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        account, channel = world
        await closed_trade(session, api_owner, account, channel, pnl="10")

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()

        assert body["by_channel"][0]["label"] == "کانال تست"


class TestExport:
    async def test_the_csv_is_the_same_report(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        """An export that disagrees with the page it came from is worse than no
        export."""
        account, channel = world
        await closed_trade(session, api_owner, account, channel, pnl="42")

        async with client(app, factory) as http:
            page = (await http.get("/api/v1/reports?range=30d", headers=auth)).json()
            csv_body = (await http.get("/api/v1/reports/export?range=30d", headers=auth)).text

        assert page["realized_pnl"] in csv_body
        assert "attachment" not in csv_body
        header, total = csv_body.lstrip("﻿").splitlines()[:2]
        assert header.split(",")[-1] == "net"
        assert total.split(",")[-1] == page["net"], "the net the page leads with"

    async def test_the_mini_apps_export_is_sent_to_the_chat(
        self, app, factory, auth, session, api_owner, world, monkeypatch
    ) -> None:
        """Its button said "the CSV is ready to download" and sent no request.

        The file now goes to the owner's chat, and it is the same file the
        download serves -- not a second rendering of the report.
        """
        account, channel = world
        await closed_trade(session, api_owner, account, channel, pnl="42")
        sent: list[dict] = []

        class Files:
            async def send_document(self, *, filename, content, caption=None) -> None:
                sent.append({"filename": filename, "content": content, "caption": caption})

        monkeypatch.setattr(app.state, "telegram_files", Files(), raising=False)

        async with client(app, factory) as http:
            resp = await http.post("/api/v1/reports/export/send?range=30d", headers=auth)
            download = await http.get("/api/v1/reports/export?range=30d", headers=auth)

        assert resp.status_code == 200, resp.text
        assert len(sent) == 1
        assert sent[0]["filename"].startswith("sst-30d-")
        assert sent[0]["filename"].endswith(".csv")
        assert sent[0]["content"] == download.content, "the same file the export serves"

    async def test_with_no_bot_the_export_says_there_is_no_chat(
        self, app, factory, auth, monkeypatch
    ) -> None:
        monkeypatch.delattr(app.state, "telegram_files", raising=False)

        async with client(app, factory) as http:
            resp = await http.post("/api/v1/reports/export/send?range=30d", headers=auth)

        assert resp.status_code == 503

    async def test_it_starts_with_a_bom_so_excel_reads_persian(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        """Without it, Excel on Windows reads UTF-8 as the system codepage and
        every Persian channel title becomes mojibake on the client's own
        machine."""
        account, channel = world
        await closed_trade(session, api_owner, account, channel, pnl="1")

        async with client(app, factory) as http:
            resp = await http.get("/api/v1/reports/export?range=30d", headers=auth)

        assert resp.text.startswith("﻿")
        assert "کانال تست" in resp.text
        assert "attachment; filename=" in resp.headers["content-disposition"]

    async def test_an_unknown_range_says_what_is_allowed(self, app, factory, auth) -> None:
        async with client(app, factory) as http:
            resp = await http.get("/api/v1/reports?range=forever", headers=auth)

        assert resp.status_code == 422
        assert "30d" in resp.json()["detail"]["allowed"]


async def signal_post(
    session: AsyncSession,
    owner: Owner,
    channel: Channel,
    message_id: int,
    *,
    revision: int = 0,
    reject: str | None = None,
    hours_ago: int = 1,
):
    from src.db.models.message import RawMessage
    from src.db.models.signal import ParsedSignal
    from src.domain.enums import RawMessageStatus, SignalType

    when = dt.datetime.now(dt.UTC) - dt.timedelta(hours=hours_ago)
    raw = RawMessage(
        owner_id=owner.id,
        channel_id=channel.id,
        tg_chat_id=channel.tg_chat_id,
        tg_message_id=message_id,
        edit_revision=revision,
        text_body="sig",
        posted_at=when,
        received_at=when,
        status=RawMessageStatus.PARSED,
    )
    session.add(raw)
    await session.flush()
    parsed = ParsedSignal(
        owner_id=owner.id,
        raw_message_id=raw.id,
        signal_type=SignalType.OPEN,
        symbol_canonical="BTC/USDT:USDT",
        side=Side.LONG,
        confidence=Decimal(1),
        reject_reason=reject,
    )
    session.add(parsed)
    await session.flush()
    return parsed


class TestTheDashboardAddsUp:
    """The client, 2026-09-16: signals must be wins + losses + rejected."""

    async def test_every_resolved_signal_is_exactly_one_of_the_three(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        account, channel = world
        won = await signal_post(session, api_owner, channel, 1)
        lost = await signal_post(session, api_owner, channel, 2)
        refused = await signal_post(session, api_owner, channel, 3)
        running = await signal_post(session, api_owner, channel, 4)
        await signal_post(session, api_owner, channel, 5)  # routed nowhere: no trade at all
        await signal_post(session, api_owner, channel, 6, reject="no_stop")  # not a signal
        edited = await signal_post(session, api_owner, channel, 1, revision=1)  # same post

        winner = await closed_trade(session, api_owner, account, channel, pnl="30", fees="1")
        winner.parsed_signal_id = won.id
        loser = await closed_trade(session, api_owner, account, channel, pnl="2", fees="3")
        loser.parsed_signal_id = lost.id
        for parsed, status, symbol in (
            (refused, TradeStatus.DENIED, "ETH/USDT:USDT"),
            (running, TradeStatus.OPEN, "SOL/USDT:USDT"),
        ):
            session.add(
                Trade(
                    owner_id=api_owner.id,
                    exchange_account_id=account.id,
                    channel_id=channel.id,
                    parsed_signal_id=parsed.id,
                    symbol=symbol,
                    side=Side.LONG,
                    status=status,
                    deny_reason="kill_switch" if status is TradeStatus.DENIED else None,
                    leverage=5,
                    risk_profile_snapshot={},
                )
            )
        await session.flush()
        assert edited.id != won.id

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=7d", headers=auth)).json()

        tally = body["signals"]
        assert tally == {"signals": 4, "wins": 1, "losses": 1, "rejected": 2, "open": 1}
        assert tally["signals"] == tally["wins"] + tally["losses"] + tally["rejected"]

    async def test_every_day_of_the_window_has_a_bar(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        account, channel = world
        await closed_trade(session, api_owner, account, channel, pnl="10", fees="1")

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=7d", headers=auth)).json()

        assert len(body["daily"]) == 7  # today and the six before it
        assert sum(Decimal(day["net"]) for day in body["daily"]) == Decimal(9)
        assert [day["day"] for day in body["daily"]] == sorted(d["day"] for d in body["daily"])

    async def test_the_balance_line_comes_from_the_samples(
        self, app, factory, auth, session, api_owner, world
    ) -> None:
        from src.db.models.account import BalanceSnapshot

        account, _ = world
        now = dt.datetime.now(dt.UTC)
        for hours, total in ((30, "1000"), (10, "1100"), (1, "1050")):
            session.add(
                BalanceSnapshot(
                    owner_id=api_owner.id,
                    exchange_account_id=account.id,
                    asset="VST",
                    free=Decimal(total),
                    used=Decimal(0),
                    total=Decimal(total),
                    taken_at=now - dt.timedelta(hours=hours),
                )
            )
        await session.flush()

        async with client(app, factory) as http:
            body = (await http.get("/api/v1/reports?range=7d", headers=auth)).json()

        totals = [Decimal(point["total"]) for point in body["balance"]]
        assert totals[0] == Decimal(1000)
        assert totals[-1] == Decimal(1050)
