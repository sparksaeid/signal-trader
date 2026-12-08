"""MT5 sizes in lots from the broker's tick value, not in crypto contracts."""

from __future__ import annotations

from decimal import Decimal

from src.domain.enums import EntryMode, InstrumentKind, RiskMode, Side, VenueKind
from src.domain.risk import RiskSettings, size_position, with_venue_costs
from src.exchanges.models import SymbolSpec

FOREX = SymbolSpec(
    symbol="EURUSD",
    exchange_symbol="EURUSD",
    base="EUR",
    quote="USD",
    settle="USD",
    tick_size=Decimal("0.00001"),
    step_size=Decimal("0.01"),
    contract_size=Decimal("100000"),
    tick_value=Decimal("1"),
    instrument_kind=InstrumentKind.FOREX,
    pip_size=Decimal("0.0001"),
    min_qty=Decimal("0.01"),
    max_qty=Decimal("100"),
)


def _settings(**overrides: object) -> RiskSettings:
    values = {
        "risk_mode": RiskMode.PERCENT_BALANCE,
        "risk_value": Decimal("1"),
        "max_risk_pct": Decimal("3"),
        "max_sl_distance_pct": Decimal("10"),
        "entry_mode": EntryMode.FIRST_ONLY,
        "max_entries": 1,
        "entry_allocation": (Decimal("100"),),
        "tp_count": 1,
        "tp_shares": (Decimal("100"),),
        "leverage": 100,
        "max_leverage": 100,
        "taker_fee_bps": Decimal("0"),
        "slippage_bps": Decimal("0"),
    }
    values.update(overrides)
    return RiskSettings(**values)  # type: ignore[arg-type]


def test_one_percent_of_ten_thousand_with_a_fifty_pip_stop_is_about_two_lots() -> None:
    sizing = size_position(
        settings=_settings(),
        side=Side.LONG,
        entry_prices=(Decimal("1.10000"),),
        stop=Decimal("1.09500"),
        market=FOREX,
        equity=Decimal("10000"),
        leverage=100,
        reference_price=Decimal("1.10000"),
    )

    # $100 risk / (500 ticks * $1 per tick) = 0.20 lots.
    assert Decimal("0.19") <= sizing.qty_total <= Decimal("0.20")
    assert sizing.qty_total % Decimal("0.01") == 0
    assert sizing.projected_loss_usd <= Decimal("100")
    assert sizing.notional_usd > Decimal("20000")


def test_fixed_lots_are_taken_as_written() -> None:
    sizing = size_position(
        settings=_settings(risk_mode=RiskMode.FIXED_QTY, risk_value=Decimal("0.50")),
        side=Side.SHORT,
        entry_prices=(Decimal("1.10000"),),
        stop=Decimal("1.10500"),
        market=FOREX,
        equity=Decimal("10000"),
        leverage=100,
        reference_price=Decimal("1.10000"),
    )
    assert sizing.qty_total == Decimal("0.50")


def test_a_size_below_the_broker_minimum_is_denied() -> None:
    import pytest

    from src.domain.deny import DenyCode, TradeDeniedError

    with pytest.raises(TradeDeniedError) as exc:
        size_position(
            settings=_settings(risk_value=Decimal("0.0001")),
            side=Side.LONG,
            entry_prices=(Decimal("1.10000"),),
            stop=Decimal("1.09500"),
            market=FOREX,
            equity=Decimal("10000"),
            leverage=100,
            reference_price=Decimal("1.10000"),
        )
    assert exc.value.denial.code is DenyCode.BELOW_MIN_NOTIONAL


def test_a_five_pip_eurusd_stop_fits_a_one_percent_budget_on_a_small_demo() -> None:
    """The crypto cost buffer is what made a valid small-account trade fail.

    A 20 bps slippage default on a 5-pip stop is a $3.76 minimum risk against a
    $0.97 budget; the broker's spread is already in the price.
    """
    settings = with_venue_costs(
        _settings(risk_value=Decimal("1"), max_risk_pct=Decimal("3")), VenueKind.MT5
    )
    sizing = size_position(
        settings=settings,
        side=Side.LONG,
        entry_prices=(Decimal("1.08500"),),
        stop=Decimal("1.08450"),
        market=FOREX,
        equity=Decimal("97.21"),
        leverage=300,
        reference_price=Decimal("1.08672"),
    )
    assert sizing.qty_total == Decimal("0.01")
    assert sizing.projected_loss_usd <= Decimal("0.97")


def test_a_crypto_spec_still_uses_the_contract_formula() -> None:
    from src.domain.enums import InstrumentKind
    from src.exchanges.models import SymbolSpec

    crypto = SymbolSpec(
        symbol="BTC/USDT:USDT",
        exchange_symbol="BTC-USDT",
        base="BTC",
        quote="USDT",
        settle="USDT",
        tick_size=Decimal("0.1"),
        step_size=Decimal("0.0001"),
        contract_size=Decimal("1"),
        instrument_kind=InstrumentKind.CRYPTO_PERP,
        min_qty=Decimal("0.0001"),
    )
    sizing = size_position(
        settings=_settings(risk_mode=RiskMode.FIXED_USD, risk_value=Decimal("100")),
        side=Side.LONG,
        entry_prices=(Decimal("70000"),),
        stop=Decimal("69000"),
        market=crypto,
        equity=Decimal("10000"),
        leverage=5,
        reference_price=Decimal("70000"),
    )
    assert sizing.qty_total > 0
    assert sizing.qty_total % Decimal("0.0001") == 0
