"""The bot, driven the way Telegram drives it.

Real ``Update`` objects through a real ``Dispatcher``, real routers, the real
owner filter, against a real database -- with only the socket replaced. So these
tests can fail for the reasons production would: a filter that lets a stranger
through, a command that reads a stale row, a button that acts on the wrong
trade.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
import pytest_asyncio
from aiogram.fsm.storage.memory import MemoryStorage

from src.bot.context import BotContext
from src.bot.dispatcher import build_dispatcher
from src.bot.keyboards import CloseCb, PauseCb, ReleaseCb
from src.config.settings import Settings
from src.db.models.trade import Trade
from src.domain.enums import Side, TradeMode, TradeStatus
from src.notifications.render import Renderer
from tests.support.telegram import OWNER_ID, RecordingSession, command, make_bot, tap

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def renderer() -> Renderer:
    return Renderer.load()


@pytest.fixture
def bot_settings() -> Settings:
    return Settings(
        _env_file=None,
        app_env="dev",
        owner_telegram_id=OWNER_ID,
        telegram_bot_token="424242:TEST-TOKEN",
        public_base_url="https://sst.example.com",
    )


@pytest.fixture
def telegram() -> RecordingSession:
    return RecordingSession()


@pytest_asyncio.fixture
async def bot(telegram: RecordingSession):
    instance = make_bot(telegram)
    yield instance
    await instance.session.close()


@pytest.fixture
def context(uow_factory, renderer, bot_settings) -> BotContext:
    return BotContext(uow=uow_factory, renderer=renderer, settings=bot_settings)


@pytest.fixture
def dispatcher(context: BotContext):
    # MemoryStorage here on purpose: the Postgres storage has its own suite, and
    # none of these commands is stateful. Using it would test it twice and make
    # every assertion below depend on a table it does not touch.
    return build_dispatcher(context, storage=MemoryStorage())


class TestOnlyTheOwner:
    async def test_a_stranger_gets_no_reply_at_all(self, dispatcher, bot, telegram) -> None:
        """Not "this bot is private": that confirms the bot is live and watched."""
        await dispatcher.feed_update(bot, command("/status", user_id=999))

        assert telegram.calls == []

    async def test_a_stranger_cannot_press_a_button_either(self, dispatcher, bot, telegram) -> None:
        """The filter is on the router, so it covers callbacks as well as text."""
        await dispatcher.feed_update(bot, tap(ReleaseCb(confirmed=True).pack(), user_id=999))

        assert telegram.calls == []

    async def test_with_no_owner_configured_nobody_passes(
        self, uow_factory, renderer, bot, telegram
    ) -> None:
        """A blank setting must not mean "anyone"."""
        settings = Settings(_env_file=None, app_env="dev", owner_telegram_id=None)
        dispatcher = build_dispatcher(
            BotContext(uow=uow_factory, renderer=renderer, settings=settings),
            storage=MemoryStorage(),
        )

        await dispatcher.feed_update(bot, command("/status"))

        assert telegram.calls == []


class TestTheCommands:
    async def test_start_introduces_the_bot_and_offers_the_panel(
        self, dispatcher, bot, telegram
    ) -> None:
        await dispatcher.feed_update(bot, command("/start"))

        assert "/status" in telegram.last
        [markup] = telegram.markups
        assert markup is not None
        assert markup.inline_keyboard[0][0].web_app is not None

    async def test_help_lists_the_commands(self, dispatcher, bot, telegram) -> None:
        await dispatcher.feed_update(bot, command("/help"))

        for expected in ("/status", "/pause", "/kill"):
            assert expected in telegram.last

    async def test_status_reports_the_system_rather_than_a_greeting(
        self, dispatcher, bot, telegram, world
    ) -> None:
        await dispatcher.feed_update(bot, command("/status"))

        text = telegram.last
        assert world.account.label in text
        assert "refresh" in telegram.buttons()[0]

    async def test_an_unknown_command_is_answered(self, dispatcher, bot, telegram) -> None:
        """Silence from a bot that just took four commands reads as broken."""
        await dispatcher.feed_update(bot, command("/nonsense"))

        assert telegram.sent


class TestTheKillSwitch:
    async def test_kill_engages_immediately_without_asking(
        self, dispatcher, bot, telegram, uow_factory
    ) -> None:
        """The same asymmetry the command-line switch chose."""
        await dispatcher.feed_update(bot, command("/kill"))

        async with uow_factory.read_only() as uow:
            state = await uow.system.get()
            assert state.kill_switch_engaged
            assert state.engaged_by == "owner"
        assert telegram.buttons() == []  # no confirmation was offered

    async def test_it_says_what_it_did_not_do(self, dispatcher, bot, telegram) -> None:
        """An owner reading this must not believe their positions were closed."""
        await dispatcher.feed_update(bot, command("/kill"))

        assert "دست‌نخورده" in telegram.last

    async def test_killing_twice_is_not_an_error(
        self, dispatcher, bot, telegram, uow_factory
    ) -> None:
        await dispatcher.feed_update(bot, command("/kill", update_id=1))
        await dispatcher.feed_update(bot, command("/kill", update_id=2))

        assert len(telegram.sent) == 2
        async with uow_factory.read_only() as uow:
            assert (await uow.system.get()).kill_switch_engaged

    async def test_resume_asks_before_it_starts_trading_again(
        self, dispatcher, bot, telegram, uow_factory
    ) -> None:
        await dispatcher.feed_update(bot, command("/kill", update_id=1))
        await dispatcher.feed_update(bot, command("/resume", update_id=2))

        assert ReleaseCb(confirmed=True).pack() in telegram.buttons()
        async with uow_factory.read_only() as uow:
            assert (await uow.system.get()).kill_switch_engaged, "still engaged until confirmed"

    async def test_confirming_releases_it(self, dispatcher, bot, telegram, uow_factory) -> None:
        await dispatcher.feed_update(bot, command("/kill", update_id=1))
        await dispatcher.feed_update(bot, tap(ReleaseCb(confirmed=True).pack(), update_id=2))

        async with uow_factory.read_only() as uow:
            state = await uow.system.get()
            assert not state.kill_switch_engaged
            assert state.kill_switch_reason is None

    async def test_cancelling_leaves_it_engaged(
        self, dispatcher, bot, telegram, uow_factory
    ) -> None:
        await dispatcher.feed_update(bot, command("/kill", update_id=1))
        await dispatcher.feed_update(bot, tap(ReleaseCb(confirmed=False).pack(), update_id=2))

        async with uow_factory.read_only() as uow:
            assert (await uow.system.get()).kill_switch_engaged

    async def test_every_press_is_audited(self, dispatcher, bot, uow_factory) -> None:
        """Who stopped trading, and when, is not a question for the logs."""
        await dispatcher.feed_update(bot, command("/kill", update_id=1))
        await dispatcher.feed_update(bot, tap(ReleaseCb(confirmed=True).pack(), update_id=2))

        async with uow_factory.read_only() as uow:
            actions = [
                row.action
                for row in await uow.audit.for_entity(entity_type="system_state", entity_id=1)
            ]
        assert "kill_switch.engaged" in actions
        assert "kill_switch.released" in actions


class TestPausing:
    async def test_pause_asks_how_long(self, dispatcher, bot, telegram) -> None:
        await dispatcher.feed_update(bot, command("/pause"))

        assert PauseCb(minutes=60).pack() in telegram.buttons()

    async def test_choosing_a_duration_pauses_for_it(self, dispatcher, bot, uow_factory) -> None:
        await dispatcher.feed_update(bot, tap(PauseCb(minutes=60).pack()))

        async with uow_factory.read_only() as uow:
            state = await uow.system.get()
            assert state.soft_pause_until is not None
            assert not state.is_trading_allowed
            remaining = state.soft_pause_until - dt.datetime.now(dt.UTC)
            assert dt.timedelta(minutes=55) < remaining <= dt.timedelta(minutes=60)

    async def test_cancelling_the_prompt_pauses_nothing(self, dispatcher, bot, uow_factory) -> None:
        await dispatcher.feed_update(bot, tap(PauseCb(minutes=0).pack()))

        async with uow_factory.read_only() as uow:
            assert (await uow.system.get()).is_trading_allowed

    async def test_resume_lifts_a_pause_without_asking(self, dispatcher, bot, uow_factory) -> None:
        """Nothing dangerous happens when trading resumes from a pause."""
        await dispatcher.feed_update(bot, tap(PauseCb(minutes=60).pack(), update_id=1))
        await dispatcher.feed_update(bot, command("/resume", update_id=2))

        async with uow_factory.read_only() as uow:
            assert (await uow.system.get()).is_trading_allowed

    async def test_resume_with_nothing_to_resume_says_so(self, dispatcher, bot, telegram) -> None:
        await dispatcher.feed_update(bot, command("/resume"))

        assert "متوقف نیست" in telegram.last


class TestClosingAPosition:
    @pytest_asyncio.fixture
    async def trade_id(self, session, owner, world) -> int:
        trade = Trade(
            owner_id=owner.id,
            exchange_account_id=world.account.id,
            symbol="BTC/USDT:USDT",
            side=Side.LONG,
            mode=TradeMode.PAPER,
            status=TradeStatus.OPEN,
            filled_qty=Decimal("0.5"),
            closed_qty=Decimal(0),
            avg_entry_price=Decimal(70_000),
            sl_price=Decimal(69_000),
            initial_sl_price=Decimal(69_000),
        )
        session.add(trade)
        await session.flush()
        return int(trade.id)

    async def test_the_first_tap_asks_rather_than_closes(
        self, dispatcher, bot, telegram, trade_id
    ) -> None:
        await dispatcher.feed_update(bot, tap(CloseCb(trade_id=trade_id).pack()))

        assert CloseCb(trade_id=trade_id, confirmed=True).pack() in telegram.buttons()
        assert "BTC/USDT:USDT" in telegram.last

    async def test_closing_a_position_that_is_gone_says_so(self, dispatcher, bot, telegram) -> None:
        """A button under a message that scrolled past three fills ago."""
        await dispatcher.feed_update(bot, tap(CloseCb(trade_id=999_999).pack()))

        assert "no such position" in telegram.last

    async def test_a_confirmed_close_without_trading_running_is_reported(
        self, dispatcher, bot, telegram, trade_id
    ) -> None:
        """The bot starts even when no exchange account did, and says which."""
        await dispatcher.feed_update(bot, tap(CloseCb(trade_id=trade_id, confirmed=True).pack()))

        assert "trading is not running" in telegram.last
