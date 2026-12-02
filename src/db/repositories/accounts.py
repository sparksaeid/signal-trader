"""Exchange account and risk profile repositories.

This is where credential encryption meets the database. Plaintext keys exist only
inside :meth:`ExchangeAccountRepository.set_credentials` and
:meth:`credentials`; everywhere else they are opaque bytes.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar

from src.db.models.account import BalanceSnapshot, ExchangeAccount
from src.db.models.channel import ChannelAccountRouting
from src.db.models.risk_profile import RiskProfile
from src.db.repositories.base import OwnerScopedRepository
from src.security.crypto import SecretBox, fingerprint


@dataclass(frozen=True)
class Credentials:
    """Decrypted API credentials.

    Deliberately not stored on the model: an ORM object gets logged, repr'd and
    serialised, and a credential that only exists inside a short-lived value
    object is one that cannot leak through any of those.
    """

    api_key: str
    api_secret: str
    passphrase: str | None = None

    def __repr__(self) -> str:  # pragma: no cover - trivial, but load-bearing
        return "Credentials(api_key='***', api_secret='***')"


class ExchangeAccountRepository(OwnerScopedRepository):
    model: ClassVar[type[ExchangeAccount]] = ExchangeAccount

    async def list_enabled(self) -> Sequence[ExchangeAccount]:
        stmt = self.scoped().where(ExchangeAccount.is_enabled.is_(True))
        return (await self.session.execute(stmt.order_by(ExchangeAccount.priority))).scalars().all()

    async def list_tradable(self) -> Sequence[ExchangeAccount]:
        """Enabled, healthy, breaker closed. Fail closed: unknown health is not tradable."""
        return [a for a in await self.list_enabled() if a.is_tradable]

    async def latest_balances(self) -> dict[int, BalanceSnapshot]:
        """The most recent balance sample for each account, in one query.

        ``DISTINCT ON`` rather than a correlated subquery or a query per row:
        the accounts screen shows every account and the dashboard shows every
        account, so "one more query per account" is the shape to avoid.
        """
        # ``scoped_on`` rather than a hand-written owner filter, which
        # tests/unit/test_owner_scoping.py refuses on sight -- and was right to:
        # the filter this replaces was correct, and correctness by inspection is
        # exactly what that test exists not to rely on.
        newest = (
            self.scoped_on(BalanceSnapshot)
            .distinct(BalanceSnapshot.exchange_account_id)
            .order_by(
                BalanceSnapshot.exchange_account_id,
                BalanceSnapshot.taken_at.desc(),
            )
        )
        rows = (await self.session.execute(newest)).scalars().all()
        return {int(row.exchange_account_id): row for row in rows}

    async def balance_trends(
        self, *, since: dt.datetime, points: int = 24
    ) -> dict[int, list[Decimal]]:
        """Each account's total balance since ``since``, thinned to ``points``.

        For the dashboard's sparkline, which read "no history" on every account
        while this table was taking a sample a minute: nothing had ever read the
        samples back. One query; the thinning is done here because the rows are
        a day of samples per account, not a history.

        Only the asset the account holds *now* -- one row per asset is written,
        and a line that stepped between VST and USDT would be drawing units.
        """
        stmt = (
            self.scoped_on(BalanceSnapshot)
            .where(BalanceSnapshot.taken_at >= since)
            .order_by(BalanceSnapshot.exchange_account_id, BalanceSnapshot.taken_at)
        )
        rows = (await self.session.execute(stmt)).scalars().all()
        current: dict[int, str] = {}
        for row in rows:  # ordered by time, so the last write per account wins
            current[int(row.exchange_account_id)] = row.asset
        series: dict[int, list[Decimal]] = {}
        for row in rows:
            account_id = int(row.exchange_account_id)
            if row.asset == current[account_id]:
                series.setdefault(account_id, []).append(row.total)
        return {account_id: self._thin(values, points) for account_id, values in series.items()}

    @staticmethod
    def _thin(values: list[Decimal], points: int) -> list[Decimal]:
        """Evenly spaced samples, always keeping the first and the last."""
        if len(values) <= points or points < 2:
            return values
        step = (len(values) - 1) / (points - 1)
        return [values[round(index * step)] for index in range(points)]

    async def get_by_label(self, label: str) -> ExchangeAccount | None:
        stmt = self.scoped().where(ExchangeAccount.label == label)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    # -- credentials -------------------------------------------------------

    async def set_credentials(
        self,
        account: ExchangeAccount,
        *,
        box: SecretBox,
        api_key: str,
        api_secret: str,
        passphrase: str | None = None,
    ) -> None:
        """Encrypt and store credentials.

        The account must already have an ``id``: the encryption AAD binds the
        ciphertext to that id, so a row has to exist before its secrets can.
        """
        if account.id is None:
            raise ValueError(
                "the account must be flushed before its credentials are encrypted: "
                "the row id is part of the encryption context"
            )

        version = account.key_version
        account.api_key_ct = box.encrypt_credential(
            api_key, account_id=account.id, field="api_key", key_version=version
        )
        account.api_secret_ct = box.encrypt_credential(
            api_secret, account_id=account.id, field="api_secret", key_version=version
        )
        account.api_passphrase_ct = (
            box.encrypt_credential(
                passphrase, account_id=account.id, field="api_passphrase", key_version=version
            )
            if passphrase
            else None
        )
        account.key_fingerprint = fingerprint(api_key)

    def credentials(self, account: ExchangeAccount, *, box: SecretBox) -> Credentials:
        """Decrypt. Raises if the account has none, rather than returning blanks."""
        if account.api_key_ct is None or account.api_secret_ct is None:
            raise ValueError(f"account {account.label!r} has no stored credentials")

        version = account.key_version
        return Credentials(
            api_key=box.decrypt_credential(
                account.api_key_ct, account_id=account.id, field="api_key", key_version=version
            ),
            api_secret=box.decrypt_credential(
                account.api_secret_ct,
                account_id=account.id,
                field="api_secret",
                key_version=version,
            ),
            passphrase=(
                box.decrypt_credential(
                    account.api_passphrase_ct,
                    account_id=account.id,
                    field="api_passphrase",
                    key_version=version,
                )
                if account.api_passphrase_ct
                else None
            ),
        )


class RiskProfileRepository(OwnerScopedRepository):
    model: ClassVar[type[RiskProfile]] = RiskProfile

    async def get_default(self) -> RiskProfile | None:
        stmt = self.scoped().where(RiskProfile.is_default.is_(True))
        return (await self.session.execute(stmt)).scalars().first()

    async def get_by_name(self, name: str) -> RiskProfile | None:
        stmt = self.scoped().where(RiskProfile.name == name)
        return (await self.session.execute(stmt)).scalar_one_or_none()

    async def resolve(
        self,
        *,
        channel_id: int | None,
        exchange_account_id: int,
        preferred_id: int | None = None,
    ) -> RiskProfile | None:
        """Most specific profile wins: the route's, then routing, account, default.

        ``preferred_id`` is what :func:`~src.trading.routing.resolve_route`
        already worked out from the routing row, the channel and the owner's
        defaults. It has to come first. This method used to skip the channel
        level entirely -- routing row, then account, then the default -- and the
        channel level is the one the Mini App writes: a channel's own gates are
        stored as ``channel.risk_profile_id``. So every channel the client gave
        its own settings traded on the default profile anyway (trade 45 on
        2026-09-15: channel 2's profile said 2% risk, the trade was sized at the
        default's 0.5%, and its snapshot names the default).

        One query per level rather than a join, because the levels short-circuit
        and the common case resolves at the first.
        """
        if preferred_id is not None:
            profile = await self.get(preferred_id)
            if profile is not None:
                return profile

        if channel_id is not None:
            stmt = (
                self.scoped_on(ChannelAccountRouting, ChannelAccountRouting.risk_profile_id)
                .where(
                    ChannelAccountRouting.channel_id == channel_id,
                    ChannelAccountRouting.exchange_account_id == exchange_account_id,
                )
                .limit(1)
            )
            profile_id = (await self.session.execute(stmt)).scalar_one_or_none()
            if profile_id is not None:
                profile = await self.get(profile_id)
                if profile is not None:
                    return profile

        stmt = (
            self.scoped_on(ExchangeAccount, ExchangeAccount.risk_profile_id)
            .where(ExchangeAccount.id == exchange_account_id)
            .limit(1)
        )
        profile_id = (await self.session.execute(stmt)).scalar_one_or_none()
        if profile_id is not None:
            profile = await self.get(profile_id)
            if profile is not None:
                return profile

        return await self.get_default()
