"""Turning a stored ``exchange_account`` row into a live adapter.

This is composition, which is why it lives in ``runtime/`` rather than in
``exchanges/``. The exchange layer knows nothing about the database and the
database knows nothing about ccxt; the wiring between them belongs to the thing
that owns both, and keeping it here is what stops that dependency running the
wrong way.

:func:`open_adapter` is the whole surface for a script or a test: it opens the
database, decrypts one account's credentials in memory, builds the adapter,
loads its markets, and closes everything again afterwards -- including on the
way out of an exception, which is how a ccxt session gets left open otherwise.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal

from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.models.account import ExchangeAccount
from src.db.models.mt5 import Mt5Link
from src.db.repositories.accounts import Credentials
from src.db.session import create_engine, create_session_factory
from src.db.uow import UnitOfWork, UnitOfWorkFactory
from src.domain.enums import Environment, ExchangeCode, PositionMode
from src.exchanges.ccxt_base import AdapterConfig
from src.exchanges.errors import ExchangeError
from src.exchanges.mt5 import Mt5Adapter
from src.exchanges.paper import CcxtPublicMarketData, PaperConfig
from src.exchanges.port import ExchangeAdapter
from src.exchanges.registry import create_ccxt_adapter, create_paper_adapter
from src.net.http import ccxt_proxy_kwargs
from src.security.crypto import SecretBox

log = get_logger(__name__)

#: A paper account's opening balance. Fixed for now; the moment the client wants
#: to paper-trade a specific account size this becomes a column rather than a
#: constant, and nothing else changes.
PAPER_STARTING_BALANCE = Decimal(10_000)

#: Whose market data a paper account uses. Paper on BingX data is paper on
#: BingX: the same specs, the same prices, the same rounding.
PAPER_DATA_VENUE = "bingx"


class AccountNotFoundError(ExchangeError):
    """No such account, or none configured at all."""


def config_for(
    account: ExchangeAccount, credentials: Credentials, settings: Settings
) -> AdapterConfig:
    """The ccxt-facing configuration for one account.

    The proxy comes from :func:`src.net.http.ccxt_proxy_kwargs` rather than being
    assembled here, so the "only one place builds clients" rule holds for ccxt
    too -- and turning the proxy off on the VPS stays one flag.
    """
    return AdapterConfig(
        account_id=account.id,
        exchange_id=account.exchange_code.value,
        api_key=credentials.api_key,
        api_secret=credentials.api_secret,
        password=credentials.passphrase,
        demo=account.environment is Environment.TESTNET,
        proxy_kwargs=ccxt_proxy_kwargs(settings),
        # The row is the source of truth for how this account trades. The
        # adapter has to know, because one-way and hedge need different order
        # shapes and the venue rejects the wrong one outright.
        position_mode=account.position_mode,
    )


def build_adapter(
    account: ExchangeAccount,
    credentials: Credentials | None,
    settings: Settings,
    *,
    uow_factory: UnitOfWorkFactory | None = None,
    link: Mt5Link | None = None,
) -> ExchangeAdapter:
    """Construct, but do not start, the adapter for one account."""
    if account.exchange_code is ExchangeCode.PAPER:
        return create_paper_adapter(
            PaperConfig(
                account_id=account.id,
                venue=PAPER_DATA_VENUE,
                starting_balance=PAPER_STARTING_BALANCE,
                default_leverage=account.default_leverage,
                position_mode=account.position_mode,
            ),
            CcxtPublicMarketData(PAPER_DATA_VENUE, proxy_kwargs=ccxt_proxy_kwargs(settings)),
        )

    if account.exchange_code is ExchangeCode.MT5:
        if uow_factory is None or link is None:
            raise AccountNotFoundError(
                "an MT5 account needs its bridge link and a tenant unit of work"
            )
        return Mt5Adapter(
            settings=settings,
            uow_factory=uow_factory,
            account=account,
            link=link,
        )

    if credentials is None:
        raise AccountNotFoundError(f"account {account.label!r} has no stored credentials")

    return create_ccxt_adapter(
        account.exchange_code,
        config_for(account, credentials, settings),
        capability_overrides=account.capability_overrides,
    )


@asynccontextmanager
async def open_adapter(
    settings: Settings, *, label: str | None = None
) -> AsyncIterator[tuple[ExchangeAccount, ExchangeAdapter]]:
    """Open one configured account as a started adapter.

    ``label`` picks an account by name; without it the highest-priority enabled
    account is used. The plaintext credentials exist only inside this function's
    frame and inside the ccxt client -- never on the ORM object, never in a log
    line, never on disk.
    """
    if settings.owner_telegram_id is None or settings.sst_master_key is None:
        raise AccountNotFoundError("OWNER_TELEGRAM_ID and SST_MASTER_KEY must both be set")

    box = SecretBox.from_settings_value(settings.sst_master_key.get_secret_value())
    engine = create_engine(settings)
    factory = create_session_factory(engine)

    adapter: ExchangeAdapter | None = None
    try:
        async with factory() as session:
            owner = await UnitOfWork(session, owner_id=0).owners.get_by_telegram_id(
                settings.owner_telegram_id
            )
            if owner is None:
                raise AccountNotFoundError("no owner row; run scripts/seed.py first")

            uow = UnitOfWork(session, owner_id=owner.id)
            account = await _pick_account(uow, label)
            credentials = (
                None
                if account.exchange_code is ExchangeCode.PAPER
                else uow.accounts.credentials(account, box=box)
            )
            adapter = build_adapter(account, credentials, settings)
            await adapter.start()
            yield account, adapter
    finally:
        if adapter is not None:
            await adapter.close()
        await engine.dispose()


@dataclass(frozen=True, slots=True)
class Misalignment:
    """One venue setting that disagrees with what the account row declares."""

    setting: str
    declared: str
    on_venue: str

    def __str__(self) -> str:
        return f"{self.setting}: we expect {self.declared!r}, the venue says {self.on_venue!r}"


async def check_alignment(adapter: ExchangeAdapter, account: ExchangeAccount) -> list[Misalignment]:
    """Compare the venue's account settings with the ones we assume.

    Position mode is the one that bites. Both modes work, and the account row
    decides which this account uses -- but the two need different order shapes,
    and a venue rejects the wrong one outright. BingX reports that as a
    complaint about a ``PositionSide`` field nothing here sets, which points at
    the wrong thing entirely. It was found by running the phase-2 bracket demo
    against a real demo account, which is exactly what the exit criterion is
    for.

    A read-only check. Fixing it is :func:`align_account`, and that is a separate
    call because changing settings on someone's exchange account is not
    something to do as a side effect of connecting to it.
    """
    problems: list[Misalignment] = []
    if adapter.capabilities.fetch_position_mode:
        on_venue = await adapter.fetch_position_mode()
        if on_venue is not account.position_mode:
            problems.append(
                Misalignment(
                    setting="position mode",
                    declared=account.position_mode.value,
                    on_venue=on_venue.value,
                )
            )
    return problems


async def align_account(adapter: ExchangeAdapter, account: ExchangeAccount) -> list[Misalignment]:
    """Apply the account row's declared settings to the venue.

    Returns what it changed. Callers are expected to have asked first: this
    alters the owner's exchange account, and it is refused rather than performed
    quietly when the settings are already correct.
    """
    fixed = await check_alignment(adapter, account)
    for problem in fixed:
        if problem.setting == "position mode":
            await adapter.set_position_mode(hedge=account.position_mode is PositionMode.HEDGE)
            log.info(
                "exchange.position_mode_aligned",
                venue=adapter.code,
                account_id=account.id,
                from_mode=problem.on_venue,
                to_mode=problem.declared,
            )
    return fixed


async def _pick_account(uow: UnitOfWork, label: str | None) -> ExchangeAccount:
    if label is not None:
        account = await uow.accounts.get_by_label(label)
        if account is None:
            raise AccountNotFoundError(f"no exchange account labelled {label!r}")
        return account

    accounts: Sequence[ExchangeAccount] = await uow.accounts.list_enabled()
    if not accounts:
        raise AccountNotFoundError(
            "no enabled exchange account; add one with "
            "`uv run python scripts/add_exchange_account.py --demo`"
        )
    return accounts[0]
