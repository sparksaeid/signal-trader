"""One started adapter per account, for the lifetime of the process.

``open_adapter`` in :mod:`src.runtime.exchanges` opens a venue, uses it, and
closes it again. That is exactly right for a script and exactly wrong for the
trading engine, which needs the same connection for hours: every open costs a
``load_markets`` -- several hundred symbols over a proxy -- and a ccxt.pro
socket that is torn down between calls streams nothing.

So the pool is built once at startup, before the reconciler runs, and every
worker asks it for the adapter it needs. Three properties are worth stating,
because each of them is a bug in one of the reference projects:

* **Markets are loaded before the first signal can arrive.** ``spec()`` is
  synchronous by design so the risk engine can stay pure; a pool that loaded
  lazily would turn the first sizing call of the day into a network round trip
  inside a database lock.
* **An account that fails to start does not stop the others.** One expired API
  key should degrade that account to "not trading", not prevent the process
  from booting and leave positions on the other accounts unmanaged.
* **Closing is unconditional.** Every adapter that started is closed on the way
  out even if another one raises while closing, because a leaked aiohttp
  session on shutdown is how a container hangs until its kill timeout.

Credentials exist only inside :meth:`AdapterPool.start`'s frame and inside the
ccxt client. They are never held on the pool, never on the ORM object, and
never in a log line.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from src.config.logging import get_logger
from src.config.settings import Settings
from src.db.base import utcnow
from src.db.models.account import ExchangeAccount
from src.db.uow import UnitOfWorkFactory
from src.domain.enums import ExchangeCode, HealthStatus
from src.exchanges.port import ExchangeAdapter
from src.runtime.exchanges import AccountNotFoundError, build_adapter
from src.security.crypto import SecretBox

log = get_logger(__name__)


class AdapterPool:
    """Started adapters, keyed by ``exchange_account.id``.

    Deliberately not a registry that constructs on demand. "Which accounts is
    this process trading?" is answered once, at startup, and stays answered --
    an adapter appearing halfway through a run would mean a position could be
    opened on an account the reconciler never swept.
    """

    def __init__(self, settings: Settings, uow_factory: UnitOfWorkFactory) -> None:
        self._settings = settings
        self._uow = uow_factory
        self._adapters: dict[int, ExchangeAdapter] = {}
        self._labels: dict[int, str] = {}
        self._failed: dict[int, str] = {}
        #: Adapters handed to us already started. We use them and do not close
        #: them -- closing something this pool did not open would pull the rug
        #: from under the caller that is still holding it.
        self._borrowed: set[int] = set()

    # ------------------------------------------------------------------ read

    def __contains__(self, account_id: int) -> bool:
        return account_id in self._adapters

    def __iter__(self) -> Iterator[tuple[int, ExchangeAdapter]]:
        return iter(self._adapters.items())

    def __len__(self) -> int:
        return len(self._adapters)

    @property
    def account_ids(self) -> list[int]:
        return sorted(self._adapters)

    @property
    def failures(self) -> dict[int, str]:
        """Accounts that could not be started, and why. Surfaced, never silent."""
        return dict(self._failed)

    def label(self, account_id: int) -> str:
        """The account's name, for a log line or a message to the owner."""
        return self._labels.get(account_id, f"#{account_id}")

    def get(self, account_id: int) -> ExchangeAdapter:
        """The adapter for one account.

        Raises rather than returning ``None``: every caller here is about to
        place or read an order, and there is no sensible way to continue
        without a venue. The error names the account, because "no adapter" on
        its own has sent people looking in the wrong place.
        """
        adapter = self._adapters.get(account_id)
        if adapter is None:
            reason = self._failed.get(account_id)
            detail = f": {reason}" if reason else ""
            raise AccountNotFoundError(f"no started adapter for account {account_id}{detail}")
        return adapter

    def find(self, account_id: int) -> ExchangeAdapter | None:
        """The adapter, or ``None``. For callers that legitimately tolerate one
        account being down -- the watchdog sweeps every account it can reach and
        reports the ones it cannot."""
        return self._adapters.get(account_id)

    # ----------------------------------------------------------- lifecycle

    async def start(self) -> None:
        """Build and start an adapter for every enabled account.

        Runs before the reconciler, which runs before ingestion. By the time a
        signal can arrive, every account this process trades has loaded its
        markets and agreed with the venue about what is open.
        """
        async with self._uow.read_only() as uow:
            accounts: Sequence[ExchangeAccount] = await uow.accounts.list_enabled()
            box = self._secret_box()
            for account in accounts:
                credentials = (
                    None
                    if account.exchange_code in (ExchangeCode.PAPER, ExchangeCode.MT5)
                    or box is None
                    else uow.accounts.credentials(account, box=box)
                )
                self._labels[account.id] = account.label
                try:
                    link = None
                    if account.exchange_code is ExchangeCode.MT5:
                        link = await uow.mt5_links.for_account(account.id)
                        if link is None:
                            raise AccountNotFoundError(
                                "the MT5 account has no connector link; re-add it"
                            )
                    adapter = build_adapter(
                        account,
                        credentials,
                        self._settings,
                        uow_factory=self._uow,
                        link=link,
                    )
                    await adapter.start()
                except Exception as exc:
                    # One bad key must not stop the process: the other accounts
                    # may hold live positions that still need managing.
                    self._failed[account.id] = f"{type(exc).__name__}: {exc}"
                    log.error(
                        "adapters.start_failed",
                        account_id=account.id,
                        label=account.label,
                        venue=account.exchange_code.value,
                        error=str(exc),
                    )
                    continue
                self._adapters[account.id] = adapter
                log.info(
                    "adapters.started",
                    account_id=account.id,
                    label=account.label,
                    venue=account.exchange_code.value,
                    environment=account.environment.value,
                )

        # **An account whose adapter never started is not healthy.**
        #
        # A failure here was logged and skipped -- right, because the other
        # accounts may hold positions that still need managing -- and then
        # nothing touched its row. So it kept whatever health it was last
        # recorded with, which for an account that worked yesterday is
        # `healthy`: `is_tradable` stayed true, the readiness panel stayed
        # green, every signal for it was dropped with `no started adapter`, and
        # the only trace was one line in the log.
        await self._mark_failures_unhealthy()

        if not self._adapters:
            log.warning("adapters.none_started", failures=self._failed)
            return
        await self.check_health()

    async def _mark_failures_unhealthy(self) -> None:
        """Write down that these accounts have no adapter, and why."""
        if not self._failed:
            return
        async with self._uow() as uow:
            for account_id, reason in self._failed.items():
                account = await uow.accounts.get(account_id)
                if account is None:  # pragma: no cover - it was read a moment ago
                    continue
                account.health_status = HealthStatus.UNHEALTHY
                account.health_error = f"the adapter did not start: {reason}"[:2000]
                account.last_health_at = utcnow()

    async def check_health(self) -> dict[int, HealthStatus]:
        """Ask every started adapter how it is, and write the answer down.

        This is where ``exchange_account.health_status`` comes from, and without
        it nothing would ever trade: the account row starts at ``unknown``, and
        the account gate refuses ``unknown`` on purpose -- an account we have
        never successfully reached is not one to size a position against.
        Recording it here rather than lazily at the first signal means the
        refusal, when it comes, is about the venue rather than about the fact
        that nobody had asked yet.

        Called at startup and by the scheduler afterwards. A failure marks that
        one account unhealthy and leaves the others alone.
        """
        found: dict[int, HealthStatus] = {}
        async with self._uow() as uow:
            for account_id, adapter in self._adapters.items():
                try:
                    report = await adapter.health_check()
                except Exception as exc:
                    status, detail = HealthStatus.UNHEALTHY, f"{type(exc).__name__}: {exc}"
                else:
                    status = HealthStatus.HEALTHY if report.ok else HealthStatus.UNHEALTHY
                    detail = report.detail

                found[account_id] = status
                account = await uow.accounts.get(account_id)
                if account is None:  # pragma: no cover - the row was just read
                    continue
                account.health_status = status
                account.health_error = None if status is HealthStatus.HEALTHY else detail[:2000]
                account.last_health_at = utcnow()
                self._mirror_breaker(account, adapter)
                self._correct_position_mode(account, adapter)

                log.info(
                    "adapters.health",
                    account_id=account_id,
                    label=self.label(account_id),
                    status=status.value,
                    detail=detail,
                )
        return found

    @staticmethod
    def _mirror_breaker(account: ExchangeAccount, adapter: ExchangeAdapter) -> None:
        """Copy the adapter's live breaker onto the row the gates read.

        **`breaker_state` and `consecutive_failures` were written by nothing.**
        The columns exist, `ExchangeAccount.is_tradable` requires the breaker to
        be closed, and `account_gate` refuses with `DenyCode.BREAKER_OPEN` --
        against a value that was `closed` from the day the row was inserted and
        never moved. `consecutive_failures` was only ever *reset* to zero, in
        three places. So the whole fence was decorative: a venue could reject
        every call for an hour and the account stayed "tradable", the settings
        screen stayed green, and `BREAKER_OPEN` was unreachable code.

        The real breaker is `Resilience`'s, in memory, per adapter -- and it is
        the one that works. This does not add a second one; it publishes the
        first, so that what the gate reads and what the Mini App shows are the
        state the adapter is actually in.

        Health is not overwritten from here. A breaker that has tripped and a
        venue that failed its health check are different facts and the panel
        shows both; the one thing that would be wrong is clearing the failure
        count on a healthy probe while the breaker is still open, which is why
        the count comes from the adapter rather than being reset here.
        """
        resilience = getattr(adapter, "resilience", None)
        breaker = getattr(resilience, "breaker", None)
        if breaker is None:  # pragma: no cover - the paper adapter has none
            return
        was = account.breaker_state
        account.breaker_state = breaker.state
        account.consecutive_failures = breaker.failures
        if account.breaker_state is not was:
            log.warning(
                "adapters.breaker_changed",
                account_id=account.id,
                was=was.value,
                now=account.breaker_state.value,
                failures=breaker.failures,
            )

    @staticmethod
    def _correct_position_mode(account: ExchangeAccount, adapter: ExchangeAdapter) -> None:
        """Write the venue's real position mode onto the row that got it wrong.

        The adapter has already adopted it -- orders are shaped correctly from
        the moment it started -- so this is not what makes trading work. What it
        does is stop the Mini App from showing a mode the account is not in, and
        stop the next boot from making the same wrong assumption before the
        adapter has had a chance to ask.

        Only ever in this direction. The row follows the venue; the venue is
        never changed to follow the row, because that is an edit to somebody's
        exchange account made as a side effect of a health check.
        """
        found = getattr(adapter, "position_mode_on_venue", None)
        if found is None or account.position_mode is found:
            return
        log.error(
            "adapters.position_mode_corrected",
            account_id=account.id,
            was=account.position_mode.value,
            now=found.value,
            detail="the venue disagreed; every order shaped for the row would have been refused",
        )
        account.position_mode = found
        # Once. The adapter keeps `position_mode_on_venue` set for the life of
        # the process, so without this the health sweep would report the same
        # disagreement every thirty seconds against a row that now agrees --
        # a permanent warning about something already fixed, which is how a
        # warning stops being read.
        adapter.declared_position_mode = found  # type: ignore[attr-defined]
        adapter.position_mode_on_venue = None  # type: ignore[attr-defined]

    def attach(self, account_id: int, adapter: ExchangeAdapter, *, label: str = "") -> None:
        """Register an adapter this pool did not build.

        For a caller that already holds a started one -- an operator script that
        opened a single account through :func:`src.runtime.exchanges.open_adapter`
        and now wants to drive the executor with it, or a test running the real
        execution path against the paper simulator. The pool does not take
        ownership: whoever opened it still closes it.
        """
        self._adapters[account_id] = adapter
        self._labels[account_id] = label or f"#{account_id}"
        self._failed.pop(account_id, None)
        self._borrowed.add(account_id)

    async def close(self) -> None:
        """Close every adapter, whatever any one of them does about it."""
        for account_id, adapter in list(self._adapters.items()):
            if account_id in self._borrowed:
                continue
            try:
                await adapter.close()
            except Exception as exc:  # pragma: no cover - shutdown must not raise
                log.warning("adapters.close_failed", account_id=account_id, error=str(exc))
        self._adapters.clear()

    # ------------------------------------------------------------- internal

    def _secret_box(self) -> SecretBox | None:
        if self._settings.sst_master_key is None:
            log.error("adapters.no_master_key", detail="SST_MASTER_KEY is not set")
            return None
        return SecretBox.from_settings_value(self._settings.sst_master_key.get_secret_value())


__all__ = ["AdapterPool"]
