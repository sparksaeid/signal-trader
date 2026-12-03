# Tasks 03 - Venues and sizing

**Feature**: `001-platform-v1`

- [x] T301 Add `VenueKind`, `InstrumentKind` and `ExchangeCode.MT5`.
- [x] T302 Extend `SymbolSpec` with contract size, tick value, volume bounds and pip size.
- [x] T303 Add MT5 lot sizing to `domain/risk.py` with Decimal and safety rounding.
- [ ] T304 Add a fake MT5 adapter backed by the command/result tables for tests.
- [x] T305 Add the real `MT5Adapter` implementing `ExchangeAdapter` over the bridge worker API.
- [x] T306 Make `AdapterPool` per-tenant and isolate a failed account.
- [ ] T307 Extend the adapter contract suite to the fake MT5 adapter.
- [x] T308 Add `test_mt5_sizing.py` covering tick value, min/step/max and zero-lot denial.
- [x] T309 Extend the account form and API for `venue_kind=MT5`.
