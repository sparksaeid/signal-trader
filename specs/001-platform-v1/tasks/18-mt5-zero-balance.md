# 18 - The MT5 card shows the funded balance, not the startup zero

Short fix from the owner's report on 2026-12-12: the real Aron account connected,
but the Mini App showed **$0** while the venue held **$10.66**.

## Root cause

The first heartbeat after a terminal login can carry a zeroed account for a beat
before the broker's state arrives. The heartbeat sampler wrote that zero into
`balance_snapshot`, and the five-minute sample window then blocked the funded
value until the next bucket. The account card reads the latest sample, so it
showed `0`.

The real account's first sample was `0` at 08:23:18; the funded sample only
appeared at 08:28:23. The bridge's own `mt5_link.account_snapshot` already held
`10.66` at 08:24:45, so the data was there and the card was reading the wrong
one.

## Tasks

- [x] T1801 **Correct a zero sample inside its bucket.** If the latest sample is
  zero, the new balance is positive and the sample is still inside the
  five-minute window, overwrite that sample in place. The card becomes truthful
  on the next heartbeat and the curve gains no false zero.
- [x] T1802 **Keep older history.** A zero sample older than the window is a
  previous bucket; leave it and insert a new funded sample.
- [x] T1803 **Pin the race.** An integration test sends a zero heartbeat
  followed by a funded one and asserts one row with the funded values.

## Acceptance

- A newly connected MT5 account shows its funded balance on the next heartbeat
  (30 s), not after five minutes.
- The balance curve has no false zero at connection.
- A genuine zero that receives funds after the window keeps its history.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

Integration test `test_a_zeroed_first_heartbeat_is_corrected_within_the_window`
covers the exact sequence. Live account 9 / `111344` holds `10.66 USD`; its
corrected sample is recorded after the v1.4.3 deployment.

Deployed 2026-12-12: v1.4.3 at `d036723` (image
`sha256:d5c6844e15fd21aa1e7b9aa1285df08d90662d4f6f4a650319145656f2d4ab16`,
readiness 200, package 1.4.3). Account 9's latest sample `2496` is `10.66 USD`
with free/equity `10.66`; the false zero sample `2484` was deleted. The
`mt5_link.account_snapshot` independently holds balance/equity `10.66` and
leverage `100`.
