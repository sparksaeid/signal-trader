# Plan 03 - Venue abstraction

**Feature**: `001-platform-v1`

## Existing port

`src/exchanges/port.py` defines `ExchangeAdapter`: lifecycle, specs, balance, positions,
entry, bracket, amend, close, cancel, reads and streams. BingX and paper implement it and
a contract suite runs against every implementation. This port is retained.

## Additions

1. `VenueKind`: `CRYPTO_PERP`, `MT5`. `ExchangeCode` gains `MT5`.
2. `SymbolSpec` gains `instrument_kind`, `contract_size`, `tick_value`,
   `tick_value_currency`, `volume_min`, `volume_step`, `volume_max`, `pip_size`.
3. `Balance` already carries free/used/equity; MT5 supplies the account currency.
4. `Capabilities` gains `multi_target_positions` (false for MT5) and
   `attached_stop` (true for MT5 through the bridge worker).

## Sizing

`src/domain/risk.size_position` currently sizes crypto contracts. It gains a branch on
`market.instrument_kind`:

- `CRYPTO_PERP`: existing formula, quantity in contracts.
- `MT5`: `risk_money / (stop_distance / tick_size * tick_value)` gives lots; round down
  to `volume_step`, clamp to `[volume_min, volume_max]`, and deny if the result is zero.
  `tick_value` is reported by the bridge worker in the account currency, so no FX conversion is
  guessed.

The planner and gates stay pure. The adapter supplies the spec, balance and current
price. No venue branch enters `trading/`.

## Adapter pool

`AdapterPool` becomes per-tenant. It reads only that tenant's accounts, starts each
enabled account's adapter, and exposes `adapter_for(account_id)`. A failed account is
isolated; the tenant's other accounts keep working.

## MT5 account row

An MT5 account uses `exchange_code=MT5`, `environment=LIVE|DEMO` and no API key columns.
Its credentials are a connector link row. The bridge worker reports the actual login, server,
currency and position mode; the core stores them for display and reconciliation.

## Contract suite

The same suite runs against BingX, paper and a fake MT5 adapter. The fake MT5 adapter
uses the command/result tables and an in-process bridge simulator, so the executor path is
tested without a terminal. A separate opt-in suite runs against a real demo terminal.
