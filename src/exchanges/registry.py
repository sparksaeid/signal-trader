"""Which adapter serves which venue, and the proof that each one fits the port.

Two jobs. The first is a lookup: a venue code in, an adapter out, with the venues
this project cannot trade refused by name rather than by a ``KeyError`` three
frames away.

The second is the one that earns the file. The ``TYPE_CHECKING`` block at the
bottom hands each concrete adapter to a function that accepts an
:class:`~src.exchanges.port.ExchangeAdapter`, so **mypy verifies that the
adapters actually satisfy the port**. Without it "everything goes through the
port" is a claim in a docstring; with it, a signature that drifts fails the
build. The tests never see this code and it never runs.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from src.domain.enums import Environment, ExchangeCode
from src.exchanges.bingx import BINGX_LIMITS, BingXAdapter
from src.exchanges.ccxt_base import AdapterConfig, CcxtAdapter
from src.exchanges.errors import NotSupportedError
from src.exchanges.paper import MarketData, PaperConfig, PaperExchangeAdapter
from src.exchanges.port import ExchangeAdapter
from src.exchanges.resilience import RateLimits, Resilience

#: Venues with a working adapter. Toobit is absent by decision, not omission:
#: ccxt cannot place a stop on it, and a stop held in our own process was
#: declined (ADR-004). Adding it means writing a transport, not an entry here.
ADAPTERS: dict[ExchangeCode, type[CcxtAdapter]] = {
    ExchangeCode.BINGX: BingXAdapter,
}

#: Per-venue rate limits, falling back to the conservative defaults.
LIMITS: dict[ExchangeCode, RateLimits] = {
    ExchangeCode.BINGX: BINGX_LIMITS,
}


@dataclass(frozen=True, slots=True)
class VenueProfile:
    """What a form needs to know to add an account on this venue.

    Declared as data rather than branched on, for the same reason the adapter
    lookup is a dict: adding a venue should be an entry here, not an ``if`` in a
    React component. The Mini App reads this through ``GET /meta/venues`` and
    renders the fields it is told about -- so a venue that wants a passphrase
    gets a passphrase box without the client knowing which venues those are.
    """

    code: ExchangeCode
    #: Always ``api_key`` and ``api_secret``; ``password`` is the passphrase some
    #: venues issue alongside the key and most do not.
    credential_fields: tuple[str, ...] = ("api_key", "api_secret")
    #: Which of :class:`~src.domain.enums.Environment` this venue can serve. BingX
    #: has no testnet: the demo account (VST) is reached with the *same* key and a
    #: swapped hostname, which is why ``environment`` had to join the account's
    #: unique constraint in migration ``b5c1e93a77d2``.
    environments: tuple[Environment, ...] = (Environment.LIVE, Environment.TESTNET)
    #: One credential serves every environment on this venue.
    shared_credential: bool = True


VENUES: dict[ExchangeCode, VenueProfile] = {
    ExchangeCode.BINGX: VenueProfile(code=ExchangeCode.BINGX),
    ExchangeCode.PAPER: VenueProfile(
        code=ExchangeCode.PAPER,
        credential_fields=(),
        environments=(Environment.PAPER,),
    ),
}


def create_ccxt_adapter(
    code: ExchangeCode,
    config: AdapterConfig,
    *,
    capability_overrides: Mapping[str, Any] | None = None,
) -> ExchangeAdapter:
    """Build the adapter for one live or demo account."""
    adapter_class = ADAPTERS.get(code)
    if adapter_class is None:
        raise NotSupportedError(
            f"no adapter for {code.value}; see ADR-004 for why Toobit is deferred",
            venue=code.value,
        )
    resilience = Resilience(
        venue=code.value,
        account_id=config.account_id,
        limits=LIMITS.get(code, RateLimits()),
    )
    return adapter_class(config, resilience=resilience, capability_overrides=capability_overrides)


def create_paper_adapter(config: PaperConfig, market_data: MarketData) -> ExchangeAdapter:
    """Build a paper account. Same port, same rows, same code path."""
    return PaperExchangeAdapter(config, market_data)


if TYPE_CHECKING:
    # Never executed. Its only purpose is to make mypy check that each concrete
    # adapter really is an ExchangeAdapter -- a Protocol is structural, so
    # nothing else would notice a method whose signature had drifted.
    def _requires_the_port(adapter: ExchangeAdapter) -> None: ...

    def _adapters_conform(live: BingXAdapter, paper: PaperExchangeAdapter) -> None:
        _requires_the_port(live)
        _requires_the_port(paper)
