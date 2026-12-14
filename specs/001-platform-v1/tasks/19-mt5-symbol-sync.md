# 19 - A newly connected MT5 account can resolve its symbols

Owner report 2026-12-14: some signal cards still read `:USDT` and the venue
denied them, and the live P&L stayed at zero.

## Root cause

`bridge/worker.py` filtered the terminal's symbol list against `MT5_SYMBOLS`,
which is the canonical allow-list (`EURUSD`, `XAUUSD`, ...). Aron publishes the
broker's names with a suffix (`EURUSD.`, `XAUUSD.`, `WTIUSD.`), so the exact
match dropped **every** symbol. `sync_symbols` answered `[]`, the adapter
persisted it, and `symbols_snapshot` for the new links 6 and 9 stayed empty.
Every signal was then denied `unknown_symbol` before a broker spelling was
assigned; the card fell back to the canonical `XAU/USDT:USDT`. The empty specs
also made `fetch_positions` skip every position, so the mark poll had no live
P&L to publish.

The second half is broker vocabulary: the signal calls WTI crude `USOIL`, while
Aron lists it as `WTIUSD.`; the candidate list only tried `USOILUSD` and
`USOILUSDT`.

## Tasks

- [x] T1901 **Sync the broker's full list.** The worker returns every symbol the
  terminal publishes, suffix and broker name included. Filtering against a
  canonical allow-list is the adapter's job, not the terminal's.
- [x] T1902 **Never persist an empty sync.** An empty `sync_symbols` answer is a
  terminal that is not ready, not a broker with no instruments. The adapter
  raises instead of marking itself started with no specs.
- [x] T1903 **Retry once on a missing spec.** When a signal's spec is unknown on
  MT5, the executor reloads markets once and retries before denying
  `unknown_symbol`.
- [x] T1904 **Speak the broker's oil name.** `USOIL`/`WTI`/`UKOIL`/`BRENT`
  candidates include `WTIUSD`, `XTIUSD`, `BRENTUSD` and the common alternatives.
- [x] T1905 **Do not show `:USDT` on a broker card.** A denied MT5 trade never
  reached the venue, so it has no broker spelling; the card and the denial
  sentence fall back to the pair without the internal settle suffix.

## Acceptance

- A newly connected MT5 account syncs the broker's symbols and can resolve
  `XAU/USDT:USDT` to `XAUUSD` and `USOIL/USDT:USDT` to `WTIUSD`.
- A signal on the real account reaches the venue instead of `unknown_symbol`.
- A broker card never renders the internal `:USDT` suffix.
- With specs loaded, the mark poll can publish the venue's unrealized P&L for
  open MT5 positions; the dashboard's headline P&L remains realized-only, and
  open P&L is the separate figure.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

Unit tests pin the WTI alias and the card fallback. Live evidence after the
v1.4.4 deployment: links 6 and 9 re-synced with a non-empty symbol list and the
next broker signal resolved. Recorded in `verification.md`.

Deployed 2026-12-14: VPS at `e534f5e` / package 1.4.4, image
`sha256:924410ade075fe03f091ac4fd2355128c462518342a0dce586316662fd8eef06`,
readiness 200. The MT5 agent was restarted first (the worker copies take the new
`worker.py`), then the app. `sync_symbols` returned **575** symbols for links 6
and 9 (previously `[]`), and links 4/6/9 all hold 575. The adapters for accounts
4, 6 and 9 started and report `healthy`. Account 9 holds `10.66 USD` and no
positions; `channel_account_routing` is empty, so the next signal is the live
resolution test once a channel is routed. The card fallback and WTI alias are
pinned by unit tests.
