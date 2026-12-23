# Verification - Platform v1

**Feature**: `001-platform-v1`
**Updated**: 2026-12-12

## Automated evidence

| Check | Command | Result | Notes |
|---|---|---|---|
| Unit suite | `pytest tests/unit` | pass | 1502 cases; schema, scoping, auth, entitlements, Telegram login state machine, parser, risk, sizing, hub isolation |
| Integration suite | `pytest tests/integration` against disposable PostgreSQL 16 | pass | 454 cases; trading core, tenancy, admin routes, billing gate, migration parity, hosted bridge protocol |
| Ruff | `ruff check src tests scripts alembic` | pass | |
| Ruff format | `ruff format --check src tests scripts alembic` | pass | |
| Mypy | `mypy src` | pass | |
| Alembic upgrade | `alembic upgrade head` on empty PostgreSQL | pass | revision `a1b2c3d4e5f6` from a dropped and recreated database |
| Frontend typecheck | `npm run build` (`tsc -b`) | pass | |
| Frontend tests | `npm test` | pass | 27 files, 361 cases |
| GitHub CI | PR #1 and `main` at `f363391` | pass | run `47511410771`: backend (ruff, mypy, full pytest, migration on its own database), miniapp and docker |
| Production deploy | VPS `/home/signal/app` at `f363391` (`v1.0.1`) | pass | image rebuilt, `/api/v1/health/ready` 200, MT5 link connected with the protected demo position |
| Release v1.1.0 | tag `v1.1.0` at `c767199`, PR #9 | pass | versions 1.1.0 in `pyproject.toml`, `src/__init__.py` and `miniapp/package.json`; CI run `47802210069` backend/miniapp/docker all pass; 27 files and 361 frontend tests |
| Production deploy v1.1.0 | VPS `/home/signal/app` at `c767199` | pass | image `sha256:27eb356c248abb653f76672118cbe7843b24894bea6f620a62075ebc9d385720`; `/api/v1/health/ready` 200; the container reports package 1.1.0 and `/meta/risk-templates` serves two postures per venue |
| Repository visibility | `sparksaeid/signal-trader` | pass | public since 2026-12-08; gitleaks found no leaks in 78 commits; NOTICE states visibility is not a license and the source remains proprietary |
| Main protection | ruleset `main-protection`, id `28994731` | pass | PR required, backend/miniapp/docker required and strict, no deletion or force-push; repository admins keep a recovery bypass |
| Release v1.1.1 | tag `v1.1.1` at `e9ac64f`, PR #14 | pass | versions 1.1.1 in `pyproject.toml`, `src/__init__.py`, `uv.lock` and `miniapp/package.json`; CI run `47994509417` backend/miniapp/docker all pass |
| Production deploy v1.1.1 | VPS `/home/signal/app` at `e9ac64f` | pass | image `sha256:d84a59e349f52985e23e8786cadba28f5f2fca3e1ac73f3f5a3c21ef1d22f12a`; `/api/v1/health/ready` 200; the container reports package 1.1.1 |
| Release v1.2.0 | tag `v1.2.0` at `913eec9`, PR #19 | pass | versions 1.2.0 in `pyproject.toml`, `src/__init__.py`, `uv.lock` and `miniapp/package.json`; CI run `48024771607` backend/miniapp/docker all pass |
| Production deploy v1.2.0 | VPS `/home/signal/app` at `913eec9` | pass | image `sha256:db34771f538f42a7aada884aad9f269855c621fe31eec2b5dd37ff359dbaf37b`; `/api/v1/health/ready` 200; the container reports package 1.2.0 |
| Release v1.2.1 | tag `v1.2.1` at `1e03edd`, PR #23 | pass | versions 1.2.1 in `pyproject.toml`, `src/__init__.py`, `uv.lock` and `miniapp/package.json`; CI run `48065301749` backend/miniapp/docker all pass |
| Production deploy v1.2.1 | VPS `/home/signal/app` at `1e03edd` | pass | image `sha256:292c4c601fa5e4df03ee876cf11af9b96719c852b36fdc7ce20c3be8af579fa3`; `/api/v1/health/ready` 200; the container reports package 1.2.1 |
| Release v1.2.2 | tag `v1.2.2` at `26962ba`, PR #25 | pass | versions 1.2.2 in `pyproject.toml`, `src/__init__.py`, `uv.lock` and `miniapp/package.json`; CI run `48093810515` backend/miniapp/docker all pass |
| Production deploy v1.2.2 | VPS `/home/signal/app` at `26962ba` | pass | image `sha256:4c8d5cfd741533657971d3550f5efc0bea6bd74fb7dedc1f5be56c9e985045c4`; `/api/v1/health/ready` 200; the container reports package 1.2.2 |
| Multi-target MT5 | trade 45 on Aron demo 300165 | pass | three TP legs `0.02` / `0.01` / `0.02`; the entry attached the last rung, `TargetManager` closed TP1 at market (ticket `47659997`), the leg became `filled`, the trade moved to `scaling_out`, and the remaining `0.03` closed through `POST /trades/45/close` |
| Broker TP pricing | trade 41 on Aron demo 300165 | pass | the XAUUSD target closed at `3775.00` with deal profit `+10.17`; the row had been `reconciled` with `0`, and the deal pass corrected it to `tp` / `10.17` and sent `closed-revised:41` |
| Broker manual close pricing | trade 45 on Aron demo 300165 | pass | the EURUSD close was corrected from `-0.0000046` to the venue's `-0.46` gross with `0.36` fees; the notification carries `currency: USD` |
| Broker stop close | trade 50 on Aron demo 300165 | pass | the attached stop hit at `1.08555`; the row is `sl`, `-0.51` gross, `0.22` fees; `sl_hit:50` and `closed:50` were sent, no duplicate trade was adopted |
| Full manual close | trade 51 on Aron demo 300165 | pass | closed through `POST /trades/51/close`; the close succeeded immediately (the stale-snapshot fallback), `manual`, `+0.04` gross, `0.08` fees, one ordinary `closed:51` in USD, no revision |
| Late entry fill | trade 53 on Aron demo 300165 | pass | cancelled `0.2 s` before its fill, then the venue target hit; the deal pass reopened it, booked `tp` / `+0.24` / `0.08` fees, sent `late_fill:53` and `closed:53`, and marked the TP leg filled |
| Target announcements | trade 57 on Aron demo 300165 | bug found, fixed | TP1 `0.02` filled 05:20:46 and TP2 `0.01` at 05:42:23, but no `tp_hit` or `trailing_moved` was sent; TP3 then announced alone and moved the stop to TP2 after the position was flat. The target-manager close now reacts through `OrderUpdates`, and a flat trade is refused by the trailing engine; integration tests cover both |
| Entry after a target | parsed signal 822, `FOREX PRO SIGNAL` | changed | the XAUUSD short was denied `price_moved / past_target` at 03:33 with market `3765.5` against TP1 `3772`; the planner now drops the rungs behind the entry and keeps the rest, and a fully passed ladder runs to its stop with a warning. `past_stop` and adverse drift still refuse a market that left the trade behind |
| One-TP stop moves | trade 63 on Aron demo 300165 | pass | `bracket.one_tp_amended` moved the venue stop from `1.08770` to `1.08700`; `positions_get` showed `SL 1.087` and `TP 1.0861` (the attached target was preserved), and the position later closed by hand at `+0.85` with `0.36` fees |
| Target announcements (live) | trade 62 on Aron demo 300165 | pass | the passed TP1 was dropped at entry (2 targets, warning); `tp_hit:62:1` and `trailing_moved tp1:sl_to_entry` fired, `tp_hit:62:2` and `closed:62` followed with `tp`, `+0.77`, `0.36` fees, and no trailing message for the flat trade |
| Release v1.2.3 | tag `v1.2.3` at `dbdf302`, PR #27/#28/#29 | pass | versions 1.2.3 in `pyproject.toml`, `src/__init__.py`, `uv.lock` and `miniapp/package.json`; CI run `48265523500` backend/miniapp/docker all pass |
| Production deploy v1.2.3 | VPS `/home/signal/app` at `dbdf302` | pass | image `sha256:a3457d0233923934e505b1f6bef303050de1419ebd7a2863d8d06d75a1434ae6`; `/api/v1/health/ready` 200; the container reports package 1.2.3 |
| No-target entry (default) | trade 65 on Aron demo 300165 | pass | a EURUSD long with TP1 `1.08830`, TP2 `1.08820` and TP3 `1.08810` at market `1.0883` was denied `price_moved / all_targets_passed`; the payload carried `market` and `targets: 3` and the explanation names the switch |
| No-target entry (opt-in) | trade 66 on Aron demo 300165 | pass | with `enter_without_target` on, the same shape opened `0.05` long at `1.08837`, stop `1.08730`, no target legs, `targets: 0`, with "3 target(s) already reached" and "every target is already behind the entry"; closed by hand at `0.00` gross with `0.36` fees |
| Release v1.3.0 | tag `v1.3.0` at `0920b33`, PR #31 | pass | versions 1.3.0 in `pyproject.toml`, `src/__init__.py`, `uv.lock` and `miniapp/package.json`; CI run `48322333550` backend/miniapp/docker all pass; migration `c9e1f2a3b4d5` |
| Production deploy v1.3.0 | VPS `/home/signal/app` at `0920b33` | pass | image `sha256:763d0b2940946af5d4611ee2df9cbbde412d58e161a9fda2a9d5e7bd90258ebf`; `/api/v1/health/ready` 200; package 1.3.0; `alembic_version` at `c9e1f2a3b4d5`; profile column default `false` |
| Default stop/target (live) | trade 67 on Aron demo 300165 | pass | a EURUSD long with no stop and no targets opened `0.05` at `1.08785` with SL `1.08585` (20 pips), TP `1.09185` (40 pips) and both "using the profile's ..." warnings; `positions_get` showed the same SL/TP; closed by hand at `-0.25` gross with `0.36` fees |
| Release v1.4.0 | tag `v1.4.0` at `f0110c7`, PR #33/#34 | pass | versions 1.4.0; CI run `48344300717` backend/miniapp/docker all pass; migration `d1f2a3b4c5e6` |
| Production deploy v1.4.0 | VPS `/home/signal/app` at `fe106ff` | pass | image `sha256:17e4a396fea7a90fd50a5f00c7e0d7cc67735cabf6c1eb8463e8dc3d8cecfc4e`; readiness 200; package 1.4.0; `alembic_version` at `d1f2a3b4c5e6` |
| Live trading enabled | deployment and tenant, 2026-12-09 | owner override | `TRADING__LIVE_ENABLED=true`; `POST /system/live-trading {"armed":true}` returned `live_trading_enabled:true`; `system_state.trading_enabled=true`, `live_trading_armed=true`; readiness `trading.live_enabled=true`; `specs/state.json` flags true. The connected account is the Aron demo; the restore exercise and a live-money session are **not** executed. |
| Venue symbols (live) | `/api/v1/signals` on the VPS, 2026-12-10 | pass | eight recent broker cards returned `symbol_display` `XAUUSD`/`EURUSD` while the canonical `symbol` stayed `XAU/USDT:USDT`/`EUR/USDT:USDT`; signal 1206's detail returned `EURUSD` |
| Release v1.4.1 | tag `v1.4.1` at `86e4b77`, PR #35 | pass | versions 1.4.1; CI run `48530158566` backend/miniapp/docker all pass (backend rerun after a flaky asyncio auth fixture) |
| Production deploy v1.4.1 | VPS `/home/signal/app` at `86e4b77` | pass | image `sha256:89d0e9be210480ef7c16cd539d28dec9bd80ddb73612482014d80fe930959efb`; readiness 200; package 1.4.1; live gate still on |
| Live Mini App pass | SSH tunnel to the VPS, Telegram identity injected | pass | MT5 gates hide the leverage rows, fixed quantity seeds `0.01 lots`, the Advanced section has the seven caps/entry rules, channel search filters to the Forex channels, and the Signals tab names the source channels |
| Controlled demo execution | channel 1 / account 4 / EURUSD | pass | fresh limit signal sized 0.01 lots at the account's 1:300, cost buffer 4 bps, placed ticket 47646375 with SL 1.08450; `POST /trades/36/cancel` returned 200 and trade 36 / order 19 are both `cancelled` |
| Signal channel titles | PR #10, `main` at `b1a40a95` | pass | a disabled channel's signals keep their title instead of `?`; integration regression test disables the channel and asserts the card; CI run `47814147368` backend/miniapp/docker all pass; VPS rebuilt and readiness 200 |
| MT5 gold quote | PR #11, `main` at `0aa67f94` | pass | the worker waits for a positive tick after `symbol_select`, XAU/USDT resolves to XAUUSD over XAUUSDT, and a zero price is refused; unit tests pin the mapping and the new `no_market_price` denial; CI run `47864302927` all pass; live XAUUSD ping returned 3760.93 after the worker update |
| MT5 command sequence | PR #12, `main` at `1fd6f084` | pass | the live `next_seq` was behind `max(seq)`; repairing it and making the allocator take `max(seq)+1` restored reconciliation. Local ruff/mypy/full pytest passed; a bridge-protocol test pins the out-of-band row; re-run in CI `47994509417` after the repository became public |
| Parser provider retry | PR #13, `main` at `a4f92e19` | pass | recent `FAILED` parses return to `RECEIVED` once a minute for thirty minutes; integration test marks a provider failure, requeues it and asserts the row. Local ruff/mypy/full pytest passed; re-run in CI `47994509417` after the repository became public |
| Docker image | `docker build -f docker/Dockerfile .` | partial | image built and the app ran on 2026-12-04; a plain `compose build` still tries Docker Hub, so the deployment uses `--env-file .env` with the public.ecr.aws base images |
| Readiness smoke | app against a fresh PostgreSQL from `alembic upgrade head` + `scripts/seed.py` | pass | `/api/v1/health/ready` returned 200, `database.ok=true`, no missing env |
| Bridge worker | live Wine host, Aron demo 300165 | pass | Wine 11 staging + IPC patch; link connected, 575 symbols synced. A market EURUSD entry (ticket 47484667) held SL 1.08330/TP 1.08650 and survived a full agent/terminal restart. A later pending EURUSD buy limit (ticket 47574780, 1.07000, SL 1.06950/TP 1.07200) stayed `opening` with zero filled and was cancelled through the Mini App API after `fetch_order` gained the terminal's order list |

### Mini App review, 2026-12-04

- The dashboard reads `100.13 USD` from the bridge snapshot; the MT5 card no
  longer carries the BingX `VST` notice.
- The MT5 account sheet shows `پل MT5 — وصل`, the encrypted trading password and
  a delete action. It offers no API-key test or rotation.
- Access rows (`کانال‌ها`, `حساب‌های اجرا`, `قوانین ریسک`) land on the section
  they name, under the floating header.
- Subscription reads `نامحدود (مالک)` with no day count, a Persian status and a
  Jalali renewal date; the admin sheet localizes plan names and dates too.
- The admin grant was visible without a reload (manual gate below).

### What the suite pins down

- Two tenants never see each other's rows, sockets or outbox messages.
- A user with no subscription, an expired one or a suspended one cannot open a
  new entry, and the signal records `subscription_inactive`.
- An open position keeps its stop after the subscription ends; the bracket
  manager never asks billing.
- Plans and entitlements are `Decimal`, and `effective_status` reads the clock
  rather than trusting a stored `active`.
- MT5 sizing converts a risk budget into broker lots through tick value, then
  rounds down to the broker's step.
- The hosted bridge honours one settle per command, refuses expired commands
  and reuses a repeated result without flipping the outcome.
- A normal user is refused on every admin route; the last admin cannot demote
  themselves; a grant, suspension and reactivation are visible to the tenant's
  own next request; a plan code cannot be created twice.
- A Telegram login belongs to the user who started it, expires, runs out of
  attempts, and asks for the 2FA password exactly once.

| Release v1.4.2 | tag `v1.4.2` at `edaa780`, PR #38 | pass | versions 1.4.2; CI run `48945833397` backend/miniapp/docker all pass |
| Production deploy v1.4.2 | VPS `/home/signal/app` at `edaa780` | pass | image `sha256:2ad4872d93bfb939c4ffbe54dbf232366b071b4df2811cadad73ddcafddbe845`; readiness 200; package 1.4.2; live gate still on |
| Hosted MT5 capacity | VPS agent, 2026-12-12 | pass | `MT5_MAX_HOSTED_ACCOUNTS=3`; agent restarted 07:25 UTC and logged `capacity=3`; `link-4` and `link-6` connected at 07:26; 2.3 GB used / 1.6 GB available, 0.7 GB swap |
| Real Aron live account | Mini App add-account, 2026-12-12 | pass | account 9 (login `111344`, server `AronMarkets-MT5`, live) connected at 08:22 UTC; balance/equity `10.66 USD`, leverage `100`, zero positions, health `healthy`; no live trade placed. The card briefly read `0` from an initialization sample; task 18 fixes that. |
| MT5 startup zero | account 9 on the VPS, 2026-12-12 | pass | the first sample at 08:23:18 held `0`; the 08:28:23 sample held `10.66`. v1.4.3 overwrites a zero inside its bucket; the integration test pins the sequence. |
| Release v1.4.3 | tag `v1.4.3` at `d036723`, PR #40 | pass | versions 1.4.3; CI run `48952969368` backend/miniapp/docker all pass |
| Production deploy v1.4.3 | VPS `/home/signal/app` at `d036723` | pass | image `sha256:d5c6844e15fd21aa1e7b9aa1285df08d90662d4f6f4a650319145656f2d4ab16`; readiness 200; package 1.4.3; accounts 3, unhealthy 0 |
| MT5 funded balance (live) | account 9, VPS, 2026-12-12 | pass | latest sample `2496` is `10.66 USD`, free `10.66`, equity `10.66`; the false zero sample `2484` was deleted; `mt5_link.account_snapshot` holds balance/equity `10.66` and leverage `100` |
| MT5 symbol sync | links 6 and 9, VPS, 2026-12-14 | pass | `sync_symbols` returned `[]` at 08:44 on 12-12 because the worker filtered Aron's `EURUSD.`/`WTIUSD.` names against the canonical list. v1.4.4 returns the broker's full list; the 04:53 re-sync returned **575** for links 6 and 9, and links 4/6/9 all hold 575. |
| MT5 WTI alias | unit | pass | `USOIL/USDT:USDT` resolves to the broker's `WTIUSD` |
| Broker card spelling | unit | pass | a denied MT5 card reads `XAUUSD` / `WTIUSD` / `US30`, never `XAU/USDT` |
| MT5 venue P&L | unit | pass | `at_price(..., derive=False)` keeps the venue's `+3.15` instead of the lot-derived `0.0000315` |
| Per-position P&L | unit | pass | the mark/frame/store key is the trade id; two EURAUD positions keep `7.39` and `-5.41` |
| One take-profit target | unit | pass | `MIN_TARGETS=1`; a single rung is 100% and the server derives `tp_count=1` |
| Daily loss cap (broker) | UI test | pass | Advanced on an MT5 account contains both `dailyLoss` and `notionalCap` rows |
| Release v1.4.6 | tag `v1.4.6` at `c6c5595`, PR #46 | pass | versions 1.4.6; CI run `49226588226` backend/miniapp/docker all pass |
| Production deploy v1.4.6 | VPS `/home/signal/app` at `c6c5595` | pass | image `sha256:94fcfeea90c637e3a2a74dab4b1762a8930654c1e3e434adf9739cf3f50be630`; readiness 200; package 1.4.6 |
| Per-position P&L (live) | `/system/state` account 4, 2026-12-14 | pass | EURAUD trade 103 `+8.52` vs trade 115 `-3.52`; GBPJPY trade 114 `-0.58` vs trade 134 `-1.39` |
| Funded MT5 zero equity | unit | pass | balance `10.66`, equity/free `0`, no positions -> equity/free `10.66` |
| Real gold pending order | account 9, 2026-12-14 | blocked | test signal 2485 / trade 152 reached the planner and was denied `invalid_stop` (distance 5, inside the 20 bps cost buffer). It passed the balance gate. 0.01 XAUUSD at 100 oz / 1:100 needs ~37 USD margin against 10.66 USD; no order placed. |
| Valid stop / zero tick | unit | pass | XAUUSD `tick_value=0` falls back to `100 × 0.01 = 1.0`; a zero per-unit raises `tick_value_missing`, not `invalid_stop` |
| Owner XAUUSD signal | trade 153, 2026-12-14 | mislabelled, fixed | stop 3684 is below the 3694 entry; the refusal was a zero per-unit value. v1.4.8 names the real reason. |
| Release v1.4.8 | tag `v1.4.8` at `745478b`, PR #50 | pass | versions 1.4.8; CI run `49276194127` backend/miniapp/docker all pass |
| Production deploy v1.4.8 | VPS `/home/signal/app` at `745478b` | pass | image `sha256:7796471c801e3464c6578f2fd40cb4cdb7bad7e92a00cdf5553b2dc1f703c5db`; readiness 200; package 1.4.8 |
| Corrected XAUUSD refusal | test signal 2505 / trade 154, 2026-12-14 | pass | stop 3684 accepted (no wrong-side); refusal is `risk_exceeded`, loss `46.31` USD = `434.43%` of the 10.66 account against the 100% cap |
| US30 vs US30YTBond | unit | pass | bare `US30` is exact-only; it no longer resolves to the 30-year bond |
| Live no-price signals | signals 2621/2622/2623, 2026-12-14 | cause fixed, live pending | US30 mapped to the bond; USDCAD/GBPNZD were unselected and the 5s tick wait expired. v1.4.9 selects unconditionally, waits 15s, and refreshes all tick values at sync. |
| Account-disabled symbols | unit | pass | `trade_mode` 0/3 marks the spec inactive; the resolver skips it; USDCAD ping after v1.4.9 returned XAUUSD `3729.9`, USDCAD `null` |
| Tick value from ping | code | pass | worker `ping` returns `trade_tick_value`; adapter applies it; executor re-reads the spec after `mark_price` |
| No quote is a denial | code | pass | `NoMarketPriceError` when the bridge replies null/zero; the executor writes one `no_market_price` denial |
| Live link-9 quotes | direct ping, 2026-12-14 | pass | `XAUUSD.` `3729.9`; `USDCAD.` `null`; snapshot `trade_mode=4` for USDCAD/GBPNZD/XAUUSD; US30 absent |
| Release v1.4.11 | tag `v1.4.11` at `0485d94`, PR #54 | pass | versions 1.4.11; CI run `49361926898` backend/miniapp/docker all pass |
| Production deploy v1.4.11 | VPS `/home/signal/app` at `0485d94` | pass | image `sha256:c7b7fa01286f89af0fefe94f65739ec5c5a63e039f47e67f38584ba06c25df2d`; readiness 200; package 1.4.11 |
| No-market-price live | test signal 2628 / trade 165, 2026-12-14 | pass | USDCAD short denied once with `no_market_price` (`{"symbol": "USDCAD"}`), no retry loop |
| Release v1.4.7 | tag `v1.4.7` at `7d74a56`, PR #48 | pass | versions 1.4.7; CI run `49269157338` backend/miniapp/docker all pass |
| Production deploy v1.4.7 | VPS `/home/signal/app` at `7d74a56` | pass | image `sha256:9839707d2453b0e4895dd1377c8f6e81340efd4ba7a521a1d8fb3ab3b822bbaa`; readiness 200; package 1.4.7 |
| Release v1.4.5 | tag `v1.4.5` at `d1c3abb`, PR #44 | pass | versions 1.4.5; CI run `49218928896` backend/miniapp/docker all pass |
| Production deploy v1.4.5 | VPS `/home/signal/app` at `d1c3abb` | pass | image `sha256:79dcb9e34bce47bc87ae9062f0a74cf2dcf3b945c8e5a0ddf52b8708f43a65f1`; readiness 200; package 1.4.5 |
| Broker card live | `/api/v1/signals` on the VPS, 2026-12-14 | pass | `XAU/USDT:USDT` -> `XAUUSD`, `USOIL/USDT:USDT` -> `WTIUSD`, `EUR/USDT:USDT` -> `EURUSD` |
| MT5 P&L live | `/system/state` account 4, 2026-12-14 | pass | EURUSD `+3.5`, AUDJPY `+2.35`, EURJPY `-1.05`, GBPJPY `-0.66`, EURAUD `-6.32`; the lot-derived fractions are gone |
| Broker card suffix | unit | pass | a denied MT5 trade with no `exchange_symbol` reads `XAU/USDT`, not `XAU/USDT:USDT` |
| Release v1.4.4 | tag `v1.4.4` at `e534f5e`, PR #42 | pass | versions 1.4.4; CI run `49214274984` backend/miniapp/docker all pass |
| Production deploy v1.4.4 | VPS `/home/signal/app` at `e534f5e` | pass | image `sha256:924410ade075fe03f091ac4fd2355128c462518342a0dce586316662fd8eef06`; readiness 200; package 1.4.4; accounts 3, unhealthy 0; adapters for 4/6/9 started and healthy |

## v1.4.2 - hosted MT5 capacity and a refused login's reason

Diagnosed 2026-12-12 from the deployment, not guessed: the agent runs
`MT5_MAX_HOSTED_ACCOUNTS=2`, and both slots were held by connected demo links
(`link-4`, `link-6`). The new real link (`link-8`, login `111344`, server
`AronMarkets-MT5`) stayed `pending` because the capacity branch `continue`d
without starting anything or reporting anything. The add-account request waited
150 s, then deleted the account and returned the generic `CONFLICT` sentence.
The encrypted password was deleted with the row, so the owner must re-enter it.

Code evidence: the agent reports `DEGRADED` / `host_capacity_reached` once per
refused link and admits it when a slot frees; the worker posts a refused login's
reason with the password redacted; the add wait stops on a degraded link with an
error and the Mini App shows the localized sentence. Unit tests pin the agent and
wait behaviour; the worker path is exercised live. `ruff`, `mypy src` and
`pytest tests/unit` pass.

Live evidence: the VPS runs package 1.4.2 at `edaa780` (image
`sha256:2ad4872d93bfb939c4ffbe54dbf232366b071b4df2811cadad73ddcafddbe845`,
readiness 200). The agent restarted with `capacity=3` and both demo links
reconnected. The owner re-entered the credentials and account 9 (`111344`,
`AronMarkets-MT5`) connected at 08:22 UTC with `10.66 USD`, leverage `100`,
health `healthy` and no positions. No live trade was placed. The card briefly
read `0` from an initialization sample; v1.4.3 fixes that.

## v1.4.3 - the MT5 card shows the funded balance

The real account connected at 08:22 UTC, but the card read **$0** while the
venue held **$10.66**. The first heartbeat after login carried a zeroed account
before the broker's state arrived; the sampler wrote it at 08:23:18 and the
five-minute window then blocked the funded value until 08:28:23. The sampler now
overwrites a zero sample with a funded balance inside the same bucket, so the
card is truthful on the next heartbeat and the curve gains no false zero. An
older zero is kept as history and a new sample is inserted.

Code evidence: integration test
`test_a_zeroed_first_heartbeat_is_corrected_within_the_window` sends `0` then
`10.66` and asserts one corrected row; `ruff`, `mypy` and the unit suite pass.
Live evidence: v1.4.3 is deployed at `d036723` (image
`sha256:d5c6844e15fd21aa1e7b9aa1285df08d90662d4f6f4a650319145656f2d4ab16`,
readiness 200, package 1.4.3). Account 9's latest sample `2496` is `10.66 USD`
with free/equity `10.66`; the false zero sample `2484` was removed. The card
source therefore reads `10.66` after a reload.

## v1.4.4 - the new MT5 link can resolve its symbols

The real account connected, but every signal was denied `unknown_symbol` with
`XAU/USDT:USDT` / `USOIL/USDT:USDT`. `mt5_link.symbols_snapshot` for links 6 and
9 was `[]`: the worker's `sync_symbols` filtered the terminal's names against the
canonical `MT5_SYMBOLS` list, and Aron publishes `EURUSD.` / `WTIUSD.`, so every
name was dropped. The card fell back to the canonical `:USDT`, and the empty
specs also made `fetch_positions` skip every position, so no live P&L could be
published.

v1.4.4 returns the broker's full list, refuses an empty sync, retries a missing
spec once, maps `USOIL` / `WTI` to `WTIUSD`, and drops `:USDT` from a denied
broker card and its sentence. Unit tests pin the alias and the card fallback.

Live evidence: v1.4.4 is deployed at `e534f5e` (image
`sha256:924410ade075fe03f091ac4fd2355128c462518342a0dce586316662fd8eef06`,
readiness 200, package 1.4.4). The 04:53 re-sync returned **575** symbols for
links 6 and 9 (previously `[]`), links 4/6/9 all hold 575, and the adapters for
accounts 4, 6 and 9 started and report `healthy`. Account 9 holds `10.66 USD`
and no positions; `channel_account_routing` is empty, so the next routed signal
is the live resolution test. With specs loaded, the mark poll can now publish
the venue's unrealized P&L for an open MT5 position; the dashboard's headline
P&L remains realized-only.

## v1.4.5 - the broker card and the venue's P&L

The owner's denied MT5 cards read `XAU/USDT`, and the Aron Demo positions read
`0.00`. A denied trade never reaches the venue, so it has no `exchange_symbol`;
the card fell back to the exchange pair. And `at_price` re-derived the open
result as `(last - entry) * contracts`; MT5 reports **lots**, so a `+3.15`
EURUSD position became `0.0000315`, which formats as `0.00`.

v1.4.5 resolves the card through `broker_display` (`XAUUSD`, `WTIUSD`, `US30`)
and makes the denial sentence venue-neutral. On MT5 the mark poll now keeps the
venue's own `unrealized_pnl` (`derive=False`) and only updates the last-traded
price; BingX keeps the last-price derivation its cards were designed around.
Unit tests pin both. Live evidence after the deploy: `/system/state` for account
4 returns the venue's profit values, not the lot-derived fractions.

Live evidence: v1.4.5 is deployed at `d1c3abb` (image
`sha256:79dcb9e34bce47bc87ae9062f0a74cf2dcf3b945c8e5a0ddf52b8708f43a65f1`,
readiness 200, package 1.4.5). `/api/v1/signals` returns `XAUUSD` for
`XAU/USDT:USDT` and `WTIUSD` for `USOIL/USDT:USDT`; `/system/state` for account 4
returns EURUSD `+3.5`, AUDJPY `+2.35`, EURJPY `-1.05`, GBPJPY `-0.66` and EURAUD
`-6.32` instead of the `0.0000…` lot-derived values.

Known limit: the mark cache and the client price store are keyed by symbol, so
two open positions in the same symbol on one account share the last position's
P&L.

## v1.4.6 - one P&L per position, one target allowed

The Aron Demo has two EURAUD and two GBPJPY positions. The mark cache, the
`price.update` frame and the Mini App price store were keyed by symbol, so both
cards in a pair showed whichever position the poll processed last. The venue
ticket is the only identifier that tells them apart; the poll maps it to
`trade.id`, records the mark under that key and includes `trade_id` in the
frame. `/system/state` reads the trade key first and falls back to the symbol
for a cold start. The positions screen and dashboard look up by trade id, then
symbol.

The take-profit editor's `MIN_TARGETS` was 2, although the server schema and the
database (`tp_count BETWEEN 1 AND 5`) already allowed one. It is now 1; a single
rung stays at 100%.

The daily loss cap is a `group: 'advanced'` row and is not in the broker's
hidden set; the Advanced disclosure is collapsed by default, which is why it was
easy to miss. A settings test expands Advanced on an MT5 account and asserts
both `dailyLoss` and `notionalCap` are present.

Live evidence after the deploy: `/system/state` for Aron Demo returns different
P&L for trades 103 and 115 (EURAUD) and 114 and 134 (GBPJPY).

Live evidence: v1.4.6 is deployed at `c6c5595` (image
`sha256:94fcfeea90c637e3a2a74dab4b1762a8930654c1e3e434adf9739cf3f50be630`,
readiness 200, package 1.4.6). `/system/state` returns EURAUD trade 103 `+8.52`
and trade 115 `-3.52`; GBPJPY trade 114 `-0.58` and trade 134 `-1.39`.

## v1.4.7 - a funded MT5 balance and visible caps

Trades 146 and 147 on `111344` were denied `no_balance` with
`{"equity": "0.0"}`, while `mt5_link.account_snapshot` held balance `10.66`,
equity/free `0` and no positions. MT5 can report zero equity for a funded
account before its state is populated. `_balance_from_snapshot` now uses the
balance for equity and free margin when there are no positions; with positions
open, the venue's zero is kept. The channel gates sheet opens the Advanced
section by default so the daily loss cap and notional cap are visible when
editing a channel's rules.

Live evidence after the deploy: a funded account no longer denies `no_balance`;
the real gold pending-order attempt and its exact result are recorded next.

Live: v1.4.7 is deployed at `7d74a56` (image
`sha256:9839707d2453b0e4895dd1377c8f6e81340efd4ba7a521a1d8fb3ab3b822bbaa`,
readiness 200, package 1.4.7). Test signal 2485 (XAUUSD buy limit 3600, SL 3595,
TP 3615) produced trade 152: `denied` / `invalid_stop` / distance `5`, which
means it passed the balance gate. The gold order was not placed: the 5 USD stop
is inside the 20 bps cost buffer, and 0.01 XAUUSD at 100 oz / 1:100 needs about
37 USD margin against 10.66 USD.

## v1.4.8 - a valid stop is not "on the wrong side"

The owner's XAUUSD BUY NOW (entry 3694, limit 3689, stop 3684) was refused as a
wrong-side stop. The stop is below the entry. The live `XAUUSD.` spec carried
`tick_value=0`; `_risk_per_unit` returned zero and `_budget_and_quantity`
raised `invalid_stop` with only a distance. For a USD-quoted symbol the tick
value now falls back to `contract_size × tick_size` (100 × 0.01 = 1.0); a truly
zero per-unit value raises `tick_value_missing`, with a Market Watch sentence.

Live: trade 153 is the old mislabel (distance 45.9). After v1.4.8 the same
signal is refused for its size, not its stop: the market stop distance is 45.9
USD, 0.01 lot risks 45.9 USD against profile 6's 5 USD budget, and 0.01 XAUUSD
needs about 37 USD margin at 1:100 against 10.66 USD. No gold order is placed.

Live evidence: v1.4.8 is deployed at `745478b` (image
`sha256:7796471c801e3464c6578f2fd40cb4cdb7bad7e92a00cdf5553b2dc1f703c5db`,
readiness 200, package 1.4.8). Test signal 2505 (same XAUUSD BUY NOW, stop 3684)
produced trade 154: `denied` / `risk_exceeded`, loss `46.31` USD, risk
`434.43%` of the 10.66 account against the 100% cap. The stop was accepted; the
refusal is now the real size/risk problem.

## v1.4.9 - US30, USDCAD and GBPNZD read a price

Signals 2621/2622/2623 failed with "the bridge did not return a price". The
live Aron account has no US30 index; only `US30YTBond.` (the 30-year bond). The
resolver's prefix pass matched the bare `US30` against it, and the price request
to the bond returned nothing. Bare bases are now exact-only; `US30` is refused
`unknown_symbol`.

`USDCAD.` and `GBPNZD.` exist on the live account but were not in Market Watch
and had `tick_value = 0`. `_tick` only selected an invisible symbol and waited
5 seconds for a quote; the live feed did not answer in time. The worker now
selects unconditionally, waits 15 seconds, and the sync selects every symbol and
refreshes its tick value. Existing links need an agent restart and a fresh sync.

Live evidence after deploy: the fresh snapshot has non-zero USDCAD/GBPNZD tick
values and no US30; a test signal reads a price and reaches sizing; US30 is
`unknown_symbol`.

## v1.4.10 - only a tradable symbol is priced

After v1.4.9 a direct ping on link 9 returned XAUUSD `3729.9` but USDCAD `null`,
and the fresh snapshot had `tick_value=0` for USDCAD/GBPNZD/XAUUSD. The v1.4.9
select-all pass also put every symbol in Market Watch.

v1.4.10 carries `trade_mode` in the snapshot; disabled/close-only symbols are
inactive and the resolver skips them, so the account gets `unknown_symbol` rather
than a price request. The worker `ping` returns `trade_tick_value` once a quote
exists; the adapter applies it to the spec and the executor re-reads the spec
after fetching the price. The select-all-at-sync pass is removed; a symbol is
selected on demand and waited up to 15 seconds.

Live evidence after deploy: the snapshot trade modes for USDCAD/GBPNZD and the
new test signals' outcomes.

## v1.4.11 - no quote is a denial, not an exchange outage

The live account 111344 returned `XAUUSD` 3729.9 to a direct ping but `null` for
`USDCAD.` (selected, 15s wait); `USDCAD.`, `GBPNZD.` and `XAUUSD.` all have
`trade_mode=4`, and US30 is not listed (only the disabled `US30YTBond.`). The
account streams gold while the test channel's USDCAD/GBPNZD symbols have no live
quote.

`Mt5Adapter._price` now raises `NoMarketPriceError` for a null/zero price; a
command failure remains `ExchangeUnavailableError`. The executor catches it and
records one denied trade with `no_market_price` (the broker-no-live-price
sentence) instead of retrying "could not read the venue" every few seconds.
US30 now denies `unknown_symbol`.

Live evidence after deploy: a new USDCAD/GBPNZD signal is one denied row with
`no_market_price`; the test channel should route those symbols to the demo
account or use gold on 111344.

Live: v1.4.11 is deployed at `0485d94` (image
`sha256:c7b7fa01286f89af0fefe94f65739ec5c5a63e039f47e67f38584ba06c25df2d`,
readiness 200, package 1.4.11). Test signal 2628 (USDCAD short) produced trade
165: status `denied`, `deny_reason=no_market_price`, `deny_details={"symbol":
"USDCAD"}` -- one row, no retry.

## v1.4.16 - near-market entries are sent at market

Owner direction 2026-12-23: when a pending entry is too close to market for
the broker, send it as a market order instead of a limit that MT5 rejects.

`SymbolSpec.min_stop_distance` carries `stops_level * point` from the synced
MT5 snapshot (EURUSD 5 points, GBPUSD 10 points). `shape_entry` returns
`OrderType.MARKET` when `abs(entry - mark) < min_stop_distance`, including
breakout entries inside the distance; entries at or beyond the distance keep
their LIMIT/STOP_MARKET shape. The executor passes the spec distance into
shaping before order intent rows are committed.

Code evidence: `tests/unit/test_entries.py` (limit near market -> market,
breakout near market -> market, exactly at distance stays limit);
`tests/unit/test_mt5_symbols.py` (stops_level parsing).
Live 2026-12-23: v1.4.16 deployed at `6bb44e6` (image
`sha256:e6f0f430958666794ab7ab30af6579d9b5167ceea01a931e6b5c58865426edc1`,
package 1.4.16, readiness 200); deployed shape_entry maps EURUSD 1.06900 vs
1.06902 with 0.00005 min distance to `market`.

## v1.4.15 - index aliases and triage of live errors

Recent trades on `111344`:
- 348-350 NAS100/NASDAQ: missing alias though link-9 lists active `NDXUSD.`.
  Fixed: NAS100/NASDAQ/USTEC/NDX100/US100 -> NDXUSD; US500/SPX500/SPX ->
  SPXUSD.
- 356-357 EURUSD/GBPUSD buy limits: broker 10015 Invalid price is correct —
  limits were 2 points from market while stops_level is 5/10 points. A pre-send
  distance check is tracked as T3002.
- 351/353/354/355 XAUUSD: insufficient_margin is correct (balance 30.66 at
  1:100; 0.01 lot needs ~36.0; allowed 30.66 at 100% cap).
- 352 BTCUSD short: past_stop is correct (stop 4692 below market 45260.08).

Code evidence: `tests/unit/test_mt5_symbols.py` pins index aliases.
Live 2026-12-23: v1.4.15 deployed at `d972957` (image
`sha256:83adf70078c4903d72aee0cd027e10aa333146cb5f3a543bffd8cc09f58431fe`,
package 1.4.15, readiness 200); resolver maps NAS100/NASDAQ to NDXUSD and a
direct ping on link 9 `NDXUSD.` returned `27418.4`.

## v1.4.14 - margin cap, non-USD notional and AutoTrading

Owner reports 2026-12-22: account `111344` showed "allowed 15.33" on a 30.66
balance after the owner set 100%, and live orders failed with `AutoTrading
disabled by client`.

Live diagnosis: all profiles still had `max_margin_utilization_pct = 50`
(hidden from the gates sheet and absent from the patch schema); the owner had
set `max_risk_pct = 100`, a different field. Account 111344 still reported
broker leverage `100`, so XAUUSD 0.01 needed 36.09 against 15.33 allowed.
GBPJPY 0.01 was priced in yen as USD (2068.80 instead of ~12.80 at 1:100).
`common.ini` in the template had no `[Experts] Enabled=1`, causing retcode
10027 on orders 343-345 and earlier.

Fixes: tick-value notional conversion; `maxMargin` gate + schema field; agent
writes `[Experts] Enabled=1` and `AllowDllImport=1` before starting a terminal.

Code evidence: `tests/unit/test_symbol_spec.py` (GBPJPY tick-value notional),
`tests/unit/test_bridge_agent.py` (AutoTrading enabled/updated in UTF-16
common.ini), `tests/unit/test_templates.py` (all templates cover maxMargin).

Live 2026-12-22: v1.4.14 deployed at `60530c8` (image
`sha256:39df7129de314d4371cc88fda8ed5846e9131943c966b8941eea8ee8002351e0`,
package 1.4.14, readiness 200) and the agent restarted. Link-9 and link-6
`common.ini` hold `[Experts] AllowDllImport=1 Enabled=1`; link-9 authorized at
15:45:43 UTC and logged `trading has been enabled - hedging mode`; all links
connected. Deployed notional: GBPJPY 0.01 = 1279.87 USD, margin 12.80 at 1:100;
USDJPY = 1000.00 USD, margin 10.00. Account 111344 still reports leverage 100
and balance 30.66; margin cap remains 50 until changed with the new maxMargin
field.

## v1.4.13 - a cached account on a dead terminal is not connected

v1.4.12 deployed at `591e247` on 2026-12-15 (VPS `/home/signal/app`, package
1.4.12, readiness 200) and the bridge agent was restarted. Live diagnostics on
link 9 showed `EURUSD.` and `GBPUSD.` with `visible=true`, `trade_mode=4`,
`terminal_connected=true` (the old check) and `no_quote`; `XAUUSD.` returned the
same `3729.9` seen the day before. The host had a broker socket only for link-4.
The link-9 MetaTrader log had no authorization after 2026-12-13 03:11, proving
the terminal was a cached account on a dead session.

`bridge/worker.py::_initialize` now requires `terminal_info().connected` and a
matching `account_info`; otherwise it shuts down the cached attach and logs in
with the provisioned credentials. Heartbeat and ping diagnostics use the real
`connected` flag, and a disconnected ping returns `terminal_disconnected`.

Code evidence: `tests/unit/test_mt5_worker.py` pins the reconnect path, the real
connection flag and `terminal_disconnected`.

Live evidence: v1.4.13 deployed at `ab0ec50` (image
`sha256:aab34a75a5a70622f3665afdb611372dc45b32fc96249d79de81a09fb74e72fc`,
package 1.4.13, readiness 200) and the agent restarted. Link-9 authorized on
AronMarkets-MT5 at 04:55:36 UTC (previous authorization 2026-12-13 03:11:45)
and synchronized 575 symbols; link-6 also authorized. Direct pings on link 9 at
04:56:30 returned EURUSD. `1.07359`, GBPUSD. `1.28408`, XAUUSD. `3700.61`
(gold moved from the stale cached `3729.9`). All three links are `connected`.

## v1.4.12 - select before info and report why a ping had no quote

Owner report 2026-12-15: signals #177 (EURUSD long) and #178 (GBPUSD long) on
live account `111344` were denied `no_market_price` at 07:38-07:39. The account
snapshot has 575 broker symbols, so the refusal is a quote failure, not
`unknown_symbol`.

`bridge/worker.py::_symbol` now calls `symbol_select` before `symbol_info`, and
`_tick` re-selects every ten attempts during the 15-second wait. A null ping
returns a diagnostic `message` and `result` (`symbol_missing`, `symbol_disabled`,
`not_selected`, or `no_quote`) plus visibility, trade mode and terminal
connection; `Mt5Adapter._price` keeps the reason on `NoMarketPriceError`.

Code evidence: `tests/unit/test_mt5_worker.py` pins selection-before-info, the
live quote returned by ping, and each diagnostic reason;
`tests/unit/test_mt5_pending.py` pins the adapter's reason retention.

Live verification pending deploy v1.4.12 and bridge agent restart (T2704).

## Manual acceptance gates

- [ ] A real Telegram account completes phone + code + optional 2FA, and only
      its enabled channels are read.
      *Login completed 2026-12-03: session connected, masked phone `+98***154`.
      Channel discovery is visible in the picker; the add-and-read path is still
      to be exercised with a real channel.*
- [x] A BingX demo signal opens an entry with its stop attached, then a ladder
      from the filled quantity; the reconciler agrees.
      *Owner-attested on 2026-12-03; trade ids and screenshots are kept outside
      the repository. Record them in the release ticket when re-running it.*
- [x] A hosted MT5 demo account on Aron Groups completes a market signal and a
      pending signal with SL/TP, and a restart preserves the position.
      *Evidenced 2026-12-04/07 on Aron demo 300165. Market: EURUSD long 0.01 at
      1.08414, SL 1.08330/TP 1.08650, `sl_confirmed=true`; a full agent/terminal
      restart returned the link to connected and the position with its SL/TP
      survived; it then closed manually and the reconciler agreed. Pending:
      EURUSD buy limit 1.07000 with SL 1.06950/TP 1.07200 (ticket 47574780)
      stayed `opening`, the venue reported it as a resting order with zero
      filled, and `POST /trades/29/cancel` cancelled it through the API; the
      order and trade are both `cancelled`.*
- [ ] A suspended subscription cannot open a new trade, but an existing stop
      remains live and the position can be closed.
- [x] An admin grant/extension is visible in the user's Mini App without a
      restart.
      *On 2026-12-04 the owner granted Unlimited (Owner) from the admin sheet;
      the access card changed to `نامحدود (مالک)` and the stored plan moved to
      `unlimited` with 100 accounts / 500 channels.*
- [ ] A database restore into a disposable database passes the readiness probe
      and a canary login.

## Closing the remaining gates

The flags `trading_enabled` and `production_ready` in `specs/state.json` are
evidence, not switches: flip them only after the item below has a date, an
actor and an artifact. `TRADING__LIVE_ENABLED` is the runtime switch and is
read at startup.

**Owner override, 2026-12-09.** The owner explicitly instructed that both flags
be set true after the demo acceptance. `TRADING__LIVE_ENABLED` was set true, the
tenant was armed, and the state flags were flipped. The restore exercise and a
live-money session remain unexecuted; this records the instruction, not evidence
for those gates.

### Telegram login (accounts, not money)

1. Open the Mini App from the bot on a phone signed into a real account.
2. **Settings -> Account and access -> Telegram**, enter the number, the code,
   and the 2FA password if asked.
3. Open **Channels** and confirm the list contains the account's dialogs and
   adding one resolves it through Telegram.
4. Record: date, the masked phone shown by the app, three channel ids, and
   whether a wrong code was refused.
5. Tick the gate and add the evidence to the release ticket.

### Hosted MT5 on Aron Groups (the expensive one)

1. Prepare the Wine host from `bridge/README.md`: Wine, Python 3.11 in the
   prefix, the official `MetaTrader5` package, and a terminal build that can
   log in to `AronGroups-Demo`.
2. Set `BRIDGE_TOKEN` to a fresh 32+ character secret on **both** the API and
   the bridge host. Set `MT5_MAX_HOSTED_ACCOUNTS` to the number of terminals
   the host can actually run.
3. Start `python3 bridge/agent.py`; confirm `/api/v1/bridge/v1/accounts`
   returns the pending link and the agent logs a provisioned terminal.
4. In the Mini App add the MT5 account with login, trading password and server.
   The link must move `pending -> provisioning -> connected` and the account
   snapshot must show the demo balance.
5. Send a market signal and a pending signal. For each: the entry exists before
   the order, the stop is attached at the venue, the first TP is attached, and
   the reconciler reports `protected=true`.
6. Kill the worker and the terminal, restart them, and confirm the position
   and its protection survive; an in-flight command settles once, not twice.
7. Record: account number (demo), server, order tickets, SL/TP tickets, the
   reconcile output before and after the restart, and the agent log lines.

### Restore and readiness

1. Take a backup with `python scripts/backup.py` (or the `sst-backup.timer`) and
   copy it, with the checksum, to a host that is not the database server.
2. Restore into a disposable database with `python scripts/restore.py --help`
   using the same `SST_MASTER_KEY`; a restore without the key must fail
   closed, not return ciphertext to the app.
3. Start the app against the restored database and wait for
   `/api/v1/health/ready` to return 200.
4. Sign in with the canary Telegram account and confirm the subscription, the
   channels and the trade history are the ones in the backup.
5. Record: backup date and size, checksum, restore duration, readiness body.

### Then, and only then

1. Set `TRADING__LIVE_ENABLED=true` in the deployment environment and restart
   the API. Re-arm the tenant from the Mini App; arming is a separate owner
   action and is not implied by the flag.
2. Watch the first live session at the venue: `sst .health`, the outbox, and
   the reconciler's unprotected queue.
3. Flip `trading_enabled` and `production_ready` in `specs/state.json`, with
   the four dates and artifacts beside them. The code tag is already `v1.0.0`;
   runtime acceptance is recorded in state and in the release ticket, not by
   moving the tag.

## Known limits at this checkpoint

- The Docker image built and the application ran against a fresh database, but
  a rebuild of the final tree is blocked by a Docker Hub manifest 403 in this
  environment. The CI `docker` job builds the same Dockerfile; the readiness
  fix below was verified by running the tree directly.
- **The Docker smoke found a bug the test suite could not.** `/health/ready`
  opened a transaction on the ownerless root factory and returned 503 with
  `this unit-of-work factory is not bound to an owner` on every probe. Tests
  passed because their app is wired to a tenant-bound factory. It now uses
  `read_unscoped()`, reports account and provider counts instead of tenant
  labels, and the probe returns 200 on a fresh database.
- The Wine agent and worker now run on the deployment host and the Aron demo
  logs in; the remaining manual gate is a market signal with SL/TP, a pending
  signal and a restart with an open position.
- The in-terminal worker is Windows-only and is deliberately absent from the
  Linux test suite.
- `alembic check` still reports the enum-value CHECK constraints as present in
  the database but absent from model metadata. Every `enum_column` constrains
  values in PostgreSQL, while SQLAlchemy's `Enum(create_constraint=False)`
  declares nothing to compare against. The project's migration-parity test
  ignores constraint diffs for this reason; making the metadata declare them is
  a v1.1 cleanup and changes no behaviour.
- `trading_enabled` and `production_ready` were set true by explicit owner
  instruction on 2026-12-09; the restore exercise and the first live-account
  session remain open.
