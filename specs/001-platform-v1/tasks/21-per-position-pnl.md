# 21 - Each position keeps its own P&L, and a single target is allowed

Owner requests 2026-12-14:

1. Two open positions in the same symbol on Aron Demo showed the same P&L.
2. The take-profit ladder could not be reduced below two targets.
3. The daily loss cap was not visible in the gates; it belongs in Advanced.

## Root cause

**P&L keying.** The mark cache, the `price.update` frame and the Mini App price
store were keyed by **symbol**. Two EURAUD positions (+7.39 and -5.41) and two
GBPJPY positions (-0.20 and -1.01) overwrote each other; every card showed the
last one the poll processed. The venue's ticket is the only identifier that
tells them apart, and the trade row already stores it as
`exchange_position_id`.

**Target count.** `MIN_TARGETS` in `miniapp/src/features/settings/shares.ts` was
2. The server schema already accepted `tp_shares` of length 1 and the database
CHECK is `tp_count BETWEEN 1 AND 5`; only the editor refused.

**Daily loss cap.** The row is `group: 'advanced'` in the gates spec and is not
in the broker's hidden set. The Advanced disclosure is collapsed by default, so
it was easy to miss; the row itself was present.

## Tasks

- [x] T2101 **Key the server mark by trade.** The poll maps the venue ticket to
  `trade.id`, records the mark under that key and includes `trade_id` in the
  frame. `/system/state` reads the trade key first and falls back to the symbol
  for a cold start.
- [x] T2102 **Key the client price by trade.** The price store uses the trade id
  when a frame carries one; the positions screen and dashboard look up by trade
  id, then symbol.
- [x] T2103 **Allow one target.** `MIN_TARGETS` is 1; the share editor keeps the
  single rung at 100% and the server derives `tp_count=1`.
- [x] T2104 **Pin the daily loss cap.** A settings test expands Advanced on a
  broker account and asserts both `dailyLoss` and `notionalCap` rows exist.

## Acceptance

- Two open positions in one symbol show their own live P&L.
- A one-target profile saves with `tp_shares=[100]` and `tp_count=1`.
- The daily loss cap is in Advanced for a broker account.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

Unit tests pin the per-trade mark and frame, the client store key, the two
same-symbol cards and the broker Advanced rows. Live evidence after the v1.4.6
deployment: `/system/state` for Aron Demo returns different P&L for trade 103
and trade 115 (EURAUD) and for 114 and 134 (GBPJPY).

Deployed 2026-12-14: v1.4.6 at `c6c5595` (image
`sha256:94fcfeea90c637e3a2a74dab4b1762a8930654c1e3e434adf9739cf3f50be630`,
readiness 200, package 1.4.6). Live: EURAUD 103 `+8.52`, 115 `-3.52`; GBPJPY 114
`-0.58`, 134 `-1.39`. The Mini App bundle contains the trade-keyed price store
and the single-target editor.
