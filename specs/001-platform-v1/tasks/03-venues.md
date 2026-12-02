# Tasks 03 - Venues and sizing

**Feature**: `001-platform-v1`

- [ ] T301 Add `VenueKind`, `InstrumentKind` and `ExchangeCode.MT5`.
- [ ] T302 Extend `SymbolSpec` with contract size, tick value, volume bounds and pip size.
- [ ] T303 Add MT5 lot sizing to `domain/risk.py` with Decimal and safety rounding.
- [ ] T304 Add a fake MT5 adapter backed by the command/result tables for tests.
- [ ] T305 Add the real `MT5Adapter` implementing `ExchangeAdapter` over the bridge worker API.
- [ ] T306 Make `AdapterPool` per-tenant and isolate a failed account.
- [ ] T307 Extend the adapter contract suite to the fake MT5 adapter.
- [ ] T308 Add `test_mt5_sizing.py` covering tick value, min/step/max and zero-lot denial.
- [ ] T309 Extend the account form and API for `venue_kind=MT5`.
