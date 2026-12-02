# Contract - Trading rules

**Feature**: `001-platform-v1`

The source project's trading discipline is retained. The following is the v1 contract.

## Money and rounding

- `Decimal` everywhere; `NUMERIC(38,18)` for quantity and `NUMERIC(24,8)` for USD.
- Prices round toward safety: a long entry rounds down, a short entry rounds up; a stop
  never widens; a target never moves past its level.
- One risk budget per position, split across entries and targets.

## Protection

- The stop is attached to the entry on BingX where the venue supports it, and on MT5 via
  the bridge worker's `sl` field.
- The ladder is placed only from the actual filled quantity.
- Trailing reacts to a take-profit fill, then places a new stop before cancelling the old
  one. No software stop watches a price.
- The reconciler runs before the first trade after a start and every 30 seconds.
- A watchdog escalates an unprotected position within `MAX_NAKED_MS`.

## Positions and accounts

- One open trade per `(account, symbol, side, entry_seq)` under the default rules.
- Parallel same-symbol positions are an explicit owner switch.
- A tiered signal is one trade per entry rung under `ladder` mode.
- In hedge mode, venue positions net; the trade rows remain per rung.

## MT5 specifics

- v1 accepts hedging accounts only.
- One take-profit per position. The first target is used; other targets produce a warning
  on the trade and are not sent to the bridge worker.
- A market signal uses a market order; a limit/stop entry uses a pending order with SL/TP
  and an expiration.
- The bridge worker is authoritative for the ticket, fill price and volume.
- A link with no heartbeat for 90 seconds is `DEGRADED`; new entries are denied, existing
  SL/TP remain with the broker.
- The core never stores or asks for the MT5 password.

## Denials

Deny codes remain stable and bilingual. New codes:

- `subscription_inactive`
- `bridge_unavailable`
- `venue_capability_missing`
- `instrument_unsupported`
- `volume_below_minimum`

## Invariants tested

- A stop is never moved against the position.
- An unknown order is not resent.
- A bracket cannot be placed without a stop leg.
- A subscription denial cannot cancel a stop.
- A trade row's owner matches its account's owner (database trigger or application check,
  tested).
