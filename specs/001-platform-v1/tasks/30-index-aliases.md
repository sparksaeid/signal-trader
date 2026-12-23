# 30 - Triage of 2026-12-22/23 errors on account 111344

Owner report 2026-12-23: several recent signals did not trade on `111344` and
errored; is this a bug or a correct refusal?

## Classification

| Trades | Symbol | Outcome | Verdict |
|---|---|---|---|
| 348, 349, 350 | NAS100 / NASDAQ | `unknown_symbol` | **Bug (fixed):** the live account lists active `NDXUSD.`; Nasdaq aliases were missing. |
| 356, 357 | GBPUSD / EURUSD long limits | broker `10015 Invalid price` | **Broker rule correct:** entry was only 2 points from market while `trade_stops_level` is 10/5 points. Platform has no pre-send distance check, so the notification is the raw broker message. |
| 351, 353, 354, 355 | XAUUSD | `insufficient_margin` | **Correct:** balance 30.66 at 1:100 needs ~36.0 margin for 0.01 lot; allowed 30.66 (maxMargin 100%). |
| 352 | BTCUSD short | `price_moved / past_stop` | **Correct:** stop 4692 is below market 45260 for a short. |

## Fix

- [x] T3001 Map index aliases: NAS100/NASDAQ/USTEC/NDX100/US100 -> NDXUSD;
      US500/SPX500/SPX -> SPXUSD.
- [x] T3002 Near-market pending entries: `SymbolSpec.min_stop_distance` now
      carries `trade_stops_level * point`; `shape_entry` sends an entry inside
      that distance as a MARKET order instead of letting MT5 reject it with
      10015 Invalid price (v1.4.16). Live 2026-12-23: deployed at `6bb44e6`
      (image `sha256:e6f0f430958666794ab7ab30af6579d9b5167ceea01a931e6b5c58865426edc1`,
      readiness 200); deployed shape_entry maps EURUSD 1.06900 against 1.06902
      with 5-point minimum to market.
- [x] T3003 Live: deploy v1.4.15 and verify a NAS100/NASDAQ signal resolves
      NDXUSD. on link 9.

Live 2026-12-23: v1.4.15 deployed at `d972957` (image
`sha256:83adf70078c4903d72aee0cd027e10aa333146cb5f3a543bffd8cc09f58431fe`,
package 1.4.15, readiness 200). Deployed resolver maps NAS100/NASDAQ to NDXUSD
and a direct ping on link 9 `NDXUSD.` returned `27418.4`.

## Evidence

Live DB: link-9 snapshot has `NDXUSD.` and `SPXUSD.` with trade_mode 4, no
`NAS*`/`US30` index; trades 356/357 payloads were LIMIT at 1.27800 / 1.06900
against marks 1.27802 / 1.06902 with stops_level 10 / 5; gold denials required
35.93-36.20 against 30.66 allowed; BTC stop 4692 vs market 45260.08.
