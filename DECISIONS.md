# Architecture decisions

Short records of choices that would otherwise be re-litigated. Each entry says what was
decided, why, and what it costs.

ADR-001 to ADR-019 are inherited from the single-owner source and remain in force where
they do not contradict the tenant decisions below. ADR-020 onward are specific to Signal
Trader v1.

---

## ADR-001 - One process, supervised tasks

> Superseded in part by ADR-025: one process still, but one `TenantRuntime` per admitted
> user rather than one owner-wide runtime. The rest of this record stands.

**Decision.** The API, the Telegram userbot, the bot, the workers, and the exchange
streams all run in a single asyncio process under a task supervisor.

**Why.** Peak load is a handful of messages per minute per tenant; the number of tenants is
bounded by the host's capacity, not by a service mesh. Splitting into services would buy
independent scaling nobody needs yet, at the price of a message broker, deployment
complexity, and distributed-state bugs.

**Cost.** One blocking call stalls everything. Mitigated structurally: `blockbuster` fails
any test that blocks the loop, and an event-loop lag probe alerts in production.

---

## ADR-002 - PostgreSQL, NUMERIC everywhere

**Decision.** PostgreSQL with `Numeric(38,18)` for quantities and `Numeric(24,8)` for USD.
`Decimal` end to end. A test walks `Base.metadata` and fails if any column is `Float`.

**Why.** All three reference projects stored money as `FLOAT`. Binary floating point cannot
represent 0.1, and these values are compared against exchange tick sizes and summed into
P&L. PostgreSQL also gives partial unique indexes, which is how several race conditions get
prevented rather than merely avoided.

---

## ADR-003 - ccxt behind our own port, not a vendor SDK

**Decision.** `ccxt.async_support` plus `ccxt.pro`, wrapped by an `ExchangeAdapter`
protocol we own. Not a venue-specific SDK.

**Why ccxt.** It already handles precision, rate limits, signing and WebSockets, and has
been free including Pro since v4. BingX is CCXT-*certified*, and `set_sandbox_mode(True)`
reaches the VST demo environment with no code of ours — which is what makes the whole of
phase 2 testable without real funds.

**Why not a vendor SDK.** Checked 2026-08-20: **BingX publishes no official Python SDK.**
Every option is a third-party wrapper by an individual. Against that, ccxt is maintained
by a large project the venue itself works with.

The stronger argument is in this client's own history. `XT Trader Telegram Bot Final` used
the vendor SDK `pyxt`, and paid for it in `services/xt_exchange.py`:

| line | what the SDK forced |
|---|---|
| 22-23 | `socks.set_default_proxy(...)` and `socket.socket = socks.socksocket` — every socket in the process, including the database, rerouted |
| 216 | `time.time = synced_time` — the process clock globally replaced to fix signing skew, never restored, compounding on each instantiation |
| 26 | `asyncio.run(...)` inside `__init__`, which only worked because construction happened before the event loop existed |
| 115 | `await asyncio.sleep(2)` on every order, to let a setting settle |

Two global monkey-patches and a two-second tax per order, all to work around one SDK. ccxt
needs none of it: the proxy is a constructor argument and the clock offset is per-client.

**Cost.** An extra layer, and ccxt can lag a venue's newest parameters. Mitigated by the
transport seam: an adapter takes a transport, so an individual method can drop to raw REST
without touching a single call site. It is an escape hatch that has not been needed, not a
prohibition.

**Not a commitment to ccxt forever.** If it blocks something specific, the seam is how we
route around it — for one method, with a test, rather than by adopting a second dependency
wholesale.

---

## ADR-004 - Toobit deferred; the stop must be held by the venue

**Decision.** BingX gets a native bracket: the stop rides on the entry order, so
the venue holds it. Toobit is included **only if** it accepts an order with the
stop attached in the same way. If it does not, Toobit is dropped and BingX is
implemented fully instead.

**Why.** The original design proposed a software stop for Toobit, managed in this
process. The client considered the risk and declined it, which is the right call:
a stop that depends on our uptime and our price feed is not a stop, and the
failure mode is an unprotected leveraged position during exactly the kind of
market move that also stresses our infrastructure.

**Consequence.** No emulated bracket manager on the critical path.

**Settled 2026-08-20 -- and it needed no live probe.** `scripts/exchange_capabilities.py`
reads the installed ccxt's own declarations:

| | BingX | Toobit |
|---|---|---|
| demo / testnet | yes (`open-api-vst.bingx.com`, same keys) | **no** |
| stop attached to the entry | yes | **no** |
| stop as a separate order | yes | **no** |
| trigger order (the TP ladder) | yes | **no** |
| `setLeverage` / `setPositionMode` | yes | **no** |
| `fetchPositions` / `watchPositions` | yes | **no** |

On ccxt 4.5.64, Toobit's `create_order` builds exactly `symbol`, `side`, `type`,
`quantity` and `price`. **Through ccxt, no stop of any kind can be placed.**

### Correction, same day: the venue is not the limitation

An initial reading of this table concluded "Toobit cannot hold a stop". That was
too strong, and the distinction matters. Toobit's own API *does* support stops:
order type `STOP` with plan types `STOP_LONG_LOSS`, `STOP_SHORT_LOSS`,
`STOP_LONG_PROFIT`, `STOP_SHORT_PROFIT`, `STOP_COMMON`, and TP/SL settable when
opening a position. `JKorf/Toobit.Net` implements them against the same REST API.

So the constraint is **ccxt's coverage, not the venue's capability** — and by
ADR-003 that is exactly what the transport seam exists for.

### Decision: deferred, not rejected

Toobit stays out of scope, on cost and sequencing rather than impossibility:

- Reaching those endpoints means hand-rolling REST signing, the order-type
  mapping, `listenKey` WebSocket handling and position reconciliation. ccxt's
  Toobit also has no `watchPositions`, so position tracking has to be built too.
  Several days of work for a second venue, before the first one trades at all.
- **There is no demo environment.** Wire-level validation costs real money on a
  real leveraged position — the same category of risk the client declined above,
  even if smaller and one-off.

Revisit *after* BingX trades end to end. By then the port, the paper adapter and
the contract suite all exist, so a hand-rolled Toobit client can be tested
against the same suite as everything else. That reduces the real-money exposure
to a single minimum-size order at the very end, instead of being the only way to
learn anything.

One caution for whoever revisits: an earlier reading of ccxt's git *master*
reported four of the flags above as supported, and the released version
disagrees. Re-run `scripts/exchange_capabilities.py` rather than trusting a
remembered answer — including this one.

**The fallback is BingX-only**, and it is a good one: BingX has a demo
environment on the same API keys, so the whole of phase 2 can be built and
exercised without risking a cent. The `ExchangeAdapter` port stays exactly as
designed, so a second venue later is a new adapter rather than a redesign -- and
a venue that cannot hold its own stop can still be added as alert-only,
notifying the owner without placing anything.

---

## ADR-005 - Constraints over discipline

**Decision.** Every class of bug found in the reference projects is prevented by a database
constraint or a type, not by a code-review rule.

**Why.** "Remember to filter by user id" produced a cross-user P&L leak. "Remember to check
for duplicates" produced re-traded reposts. Those are now UNIQUE indexes.

---

## ADR-006 - No Redis

**Decision.** asyncio queues for in-process work, a PostgreSQL outbox table for
notifications, PostgreSQL for the bot's FSM state.

**Why.** One process, one owner. Redis would add an operational dependency to replace two
things the database already does well. The outbox also has the property that matters most:
a state change and its notification commit in the same transaction.

---

## ADR-007 - Mini App on the same origin

**Decision.** FastAPI serves the built bundle, the REST API and the WebSocket from one
origin. In development it proxies unmatched paths to the Vite dev server.

**Why.** Telegram Mini Apps require a public HTTPS origin. One origin means one tunnel, no
CORS configuration, and no mixed-origin cookie or WebSocket problems.

---

## ADR-008 - Flat layout, package directory named `src`

**Decision.** The Python package lives at `src/` in the repository root. Imports
read `from src.db.models import Trade`.

**Why.** The client is the maintainer and asked for it directly, twice, having
found the conventional `src/<package>/` nesting to be one level of indirection
with nothing in it. For an application that is only ever deployed from this
repository -- never published to an index, never imported by another project --
that objection is fair, and a layout the maintainer finds legible is worth more
than convention.

**Cost, stated honestly.** `src` is a generic top-level package name. If a
dependency ever ships its own top-level `src` module, the two collide. This is
rare and would surface immediately as an import error rather than as silent
misbehaviour, and reversing the decision is one rename plus one search-and-replace.

---

## ADR-009 - Position mode is data, and hedge is the default

**Decision.** One-way and hedge are both supported. `exchange_account.position_mode`
decides which, per account, and the adapter shapes its orders from it. New accounts
default to **hedge**.

**Why this came up.** Phase 2's exit script was the first thing to place an order on
the real BingX demo account, and every order came back with:

```
109400  In the Hedge mode, the 'PositionSide' field can only be set to LONG or SHORT.
```

The order was correctly formed. The account was simply in hedge mode while the code
assumed one-way, and the venue's way of saying so names a field no call site in this
project sets - so the error points at the wrong thing entirely. The client then asked
for hedge to be the basis, with the choice exposed to the user later.

**What it cost.** Less than expected, because the schema was already right:
`uq_trade_open_slot` is `(exchange_account_id, symbol, side)`, so one active long and
one active short per symbol were always representable. **No migration.** The changes
were in the adapters:

| | one-way | hedge |
|---|---|---|
| ccxt order params | nothing | `hedged: True`, from which ccxt derives `positionSide` |
| `setLeverage` | one call, `side=BOTH` | **two** calls, `side=LONG` and `side=SHORT` |
| paper positions | keyed by symbol; an opposing order nets off | keyed by `(symbol, side)` |

Leverage being two calls is the easy one to miss: it belongs to a position side, and
setting it for the long while leaving the short at its old value is a half-applied
setting that only becomes visible on the trade that loses.

**Fail closed, not fail confusing.** `Capabilities.fetch_position_mode` and
`ExchangeAdapter.fetch_position_mode()` read the venue's actual setting, and
`runtime/exchanges.check_alignment` compares it against the row. A mismatch is one
sentence before any order is placed, naming both fixes: `--align` to change the venue,
`scripts/account_settings.py` to change the row. The check is read-only - connecting
to an account must not quietly reconfigure it.

**Cost, stated honestly.** Two modes is two code paths and two sets of tests, and only
one of them is exercised against a real venue at a time. The paper adapter simulates
both, and the contract suite runs against whichever the account declares.

---

## ADR-010 - The risk engine is pure, and the planner is the only sizing path

**Decision.** All sizing, ladder building and gate evaluation is pure `Decimal` with
no I/O. `trading/planner.plan_trade` is the single entry point, and phase 5's
executor calls it and places what it returns.

**Why pure.** Every branch is reachable from a test with plain values - no database,
no exchange, no clock. "The daily loss limit was already hit" is one field on a
context object rather than a fixture, and the hypothesis suite can throw thousands of
edge-case inputs at the sizing math for free. The reference projects mixed the risk
calculation into the order-placing coroutine, so the only way to test a sizing change
was to place an order.

**Why one path.** The Mini App's dry-run screen and the live executor call the same
function. If they were separate, they would agree on the day they were written and
diverge on the first bug fix - and the screen the owner trusts would stop describing
what the bot actually does.

**Layering.** `domain/` knows nothing about `exchanges/`. The risk engine needs a
venue's tick size, so `domain/money.Market` is a Protocol that `SymbolSpec` satisfies
structurally; a `TYPE_CHECKING` block makes mypy prove it. `RoundDir` and
`quantize_to_step` moved from `exchanges/models.py` into `domain/money.py`, because
rounding money is not something the exchange layer gets to have an opinion about.

**Gates fail closed, by construction.** A gate returns a `Denial` or `None`, and the
runner turns any exception into `GATE_ERROR`. A check that could not be evaluated has
not passed. The reference ran its gates inside a `try` that swallowed everything, so
a database hiccup during the daily-loss check read as "no loss today".

Writing the timezone gate reproduced that exact mistake in a first draft: `local_now`
fell back to UTC when `ZoneInfo` could not resolve the profile's zone. There is no
system timezone database on Windows or in a slim container, so `Asia/Tehran` raises
there and the fallback ran every trade window 3.5 hours early. `tzdata` is now a
dependency and the fallback is gone.

**Cost.** Two settings objects (`RiskSettings`, `GateSettings`) built from one
`RiskProfile` row, and a `GateContext` the caller has to populate before evaluating.
That population is real work, and it is deliberately the executor's - it is also
where the single `SELECT ... FOR UPDATE` on `daily_stat` belongs.

## ADR-011 - Nothing this process holds is a stop

**Date:** 2026-08-25. **Status:** accepted. Restates and widens ADR-004 at the client's
instruction.

**Decision.** No protective behaviour in this system may depend on the bot being alive.
Every stop and every take-profit is an order the venue holds and would honour with the
process switched off. A feature that cannot be built that way is not built.

**Why it came up.** Phase 5 added trailing, and trailing is the shape of feature that
invites simulation: watch the price, and when it gets far enough, close the position
yourself. The client stopped that in advance - in MetaTrader the trailing was the
*terminal's*, not the bot's, and a stop that lives in a Python process is only as good
as that process's uptime and its price feed.

**What was built instead.** Trailing here never reads a price. It reacts to a
take-profit *order filling* - a venue event - and responds by placing a new
`STOP_MARKET` on the venue and cancelling the old one, in that order. At every instant
the stop is the exchange's. If the bot dies after TP1, the position keeps whichever
stop was last placed, which is the safe direction.

**What this rules out**, and each was considered:

| ruled out | why |
|---|---|
| a software stop for a venue that has none | ADR-004 already; this is the same rule |
| percentage trailing that follows the price tick by tick | needs a live feed and a live process; a gap through the stop while we are down is a loss nobody bounded |
| closing a position because *our* price says a level was hit | the venue's matching engine is the only authority on that |

**The absence is structural, not a note.** `TRADING__EMULATED_STALE_SECONDS`, a
placeholder for a software stop, is deleted from settings and from `.env.example`, with
the reason written where the setting used to be. `Capabilities` already treats ccxt's
`'emulated'` as unsupported, and `BracketMode.EMULATED` remains an enum value nothing
sets.

**What still depends on uptime**, stated because pretending otherwise would be the same
dishonesty in a smaller place: an unfilled entry is not expired while the bot is down;
the stop is not *moved* to break-even while it is down; and `limit_then_market` does not
chase. All three fail toward doing nothing, which is why they are acceptable and a
software stop is not.

## ADR-012 - Bracket legs stay sequential

**Date:** 2026-08-25. **Status:** accepted. Closes the debt phase 2 recorded.

**Decision.** The take-profit ladder is placed one order at a time, even on a venue whose
`createOrders` we could call. `Capabilities.batch_orders` stays a fact we record and do
not act on.

**Why phase 2 deferred it.** A batch that raises after partly succeeding leaves the
caller unable to say which legs are live, and re-placing would double the ladder.

**Why it is now closable rather than still open.** That objection no longer holds: every
leg's client order id is committed before anything is sent, so an ambiguous batch is
settled leg by leg through `find_order_by_client_id`, which is machinery the reconciler
already runs and phase 5 tested. Batching could be made safe.

**Why it is still not worth doing.** The benefit is round trips, and the round trips are
not on the path that matters. The stop rides on the entry order, so the position is
protected from the instant it exists; the ladder is placed afterwards, and four
sequential legs cost a few hundred milliseconds during which the position is already
safe. Against that: BingX's behaviour on a partial batch failure is unmeasured, and the
alternative is a second code path exercised by nothing.

**What would change it.** A measurement against the demo account showing how BingX
reports a partly-failed batch, plus a reason to care about the latency - a ladder wide
enough that the sequential cost is visible in fills, which three or four legs is not.

## ADR-013 - One profile the owner owns, and templates that only fill a form

**Date:** 2026-09-07. **Status:** accepted. Supersedes the two-profile seed.

**Decision.** A fresh database gets exactly one risk profile. The two starter
postures -- «محافظه‌کارانه» and «تهاجمی» -- are **templates**: `src/domain/templates.py`,
served by `GET /meta/risk-templates`, applied by a button that fills the gates
form and writes nothing. The profile is not named on screen.

**What was wrong with two rows.** `scripts/seed.py` wrote both, and the Mini App
edits `profiles.find(is_default)` and only that. So the aggressive row existed,
could never be seen or chosen, and made the settings look like a two-way switch
that was in fact a single set of rules. The name was the worse half: a profile
called "conservative" goes on being called that at 5% risk, and a label that
cannot stay true is a label that misleads exactly when it matters.

**Why a template rather than a mode.** A mode owns its values -- picking one
means giving up the ones you set. The client asked for the opposite: every
parameter freely settable, with the postures as a quick start. A template that
fills the form and saves nothing gives both, and it makes the moment of
commitment the Save button it already was.

**Why it saves nothing.** The alternative -- apply-and-persist -- is one tap that
rewrites nine rules on a live trading account with no preview. Filling the form
puts every proposed value on screen next to the value it replaces, and the owner
can walk away.

**Why templates only set gates the screen shows.** Applying a template that also
changed the trailing ladder or the symbol allow-list, neither of which has a
screen, would move nine visible rows and a tenth invisible rule. The set is the
gates sheet's own rows minus its two USD limits, and those two are excluded on
purpose: a daily loss limit and a notional cap mean nothing without an account
size, so a guess hands a small account a cap it can never reach or a large one a
limit that stops it on the first trade. `tests/unit/test_templates.py` reads
`gates.ts` and fails if that ever drifts.

**What it cost, and this is the interesting part.** Wiring templates found that
`max_entries` was not settable at all. `entry_mode` was, and the planner
truncates a signal's entries to `max_entries` -- so switching the seeded profile
to "ladder" placed exactly the single order `first_only` would have placed, while
the screen said it laddered in. The templates could not be applied without
fixing it, which is a fair argument that the feature was worth building for
what it forced into view.

**What it also forced.** Two CHECKs span a pair of columns -- `max_leverage >=
leverage`, and `entry_allocation`'s length matching `max_entries` -- and the sheet
reaches one side of each. `src/domain/profile_edit.py` repairs rather than
refuses: `leverage` has no row on the sheet, so a 422 saying "lower it first"
names a control the owner does not have. The repair is recorded in the audit row
alongside the edit that caused it, because a field the owner did not send still
changed.

**What would change it.** More than one account with genuinely different rules,
which is the point at which named profiles start describing something real
again. Routing already supports it -- `channel_account_routing.risk_profile_id`
and `exchange_account.risk_profile_id` both resolve -- so this is a UI decision,
not a schema one.

## ADR-014 - The lock is reentrant, and the components share one table

**Date:** 2026-09-07. **Status:** accepted.

**Decision.** `KeyedLocks.hold` passes straight through when the task asking for
a key already holds it, and the three components that serialise on it -- the
executor, the bracket manager and the closer -- take the table `application.py`
builds rather than each making their own.

**What was wrong.** Both halves were broken and the second hid the first.

`self._locks = locks or KeyedLocks()` looks unremarkable. `KeyedLocks` defines
`__len__`, so a table holding no keys -- which is every table at the moment it is
injected -- is falsy, and each constructor quietly built a private one. Nothing
failed and nothing logged. The effect was that the cross-component layer did not
exist: the executor's lock did not exclude the bracket manager's, so two
coroutines racing to place the take-profit ladder for one trade could both read
"no legs yet" and both place one -- the race `runtime/locks.py` says no database
constraint catches, because both ladders are legitimate rows.

Fixing that exposed a deadlock. `Closer.close` takes `trade_key` and, still
holding it, resizes the protection through `BracketManager.sync`, which takes
the same key; `_expire_one` reaches it twice more. With one real shared table and
a plain `asyncio.Lock` the close never returns -- and `hold` has no timeout, so
the lock is never released either and every later operation on that market waits
behind it forever. A process restart is the only exit.

**Why reentrancy rather than moving the call out of the lock.** Close-then-resize
is one operation. `trading/closer.py` says a partial close must leave a stop
covering what remains; splitting the two opens a window where the position is
half closed and its stop still covers the whole. What the lock exists to prevent
is two *tasks* touching one position at once, and a task waiting on itself was
never that. Re-entry is therefore scoped to the owning task -- keyed on the key
alone it would let two signals for one symbol run concurrently, which is the
whole point of the lock.

**Why the tests could not see it.** Every fixture built its own `KeyedLocks`, so
the suite ran a wiring production does not have. They now share one. The lesson
generalises: a fixture that assembles components differently from the
composition root is testing a different program, and the difference is invisible
precisely where it matters.

**What would change it.** Nothing foreseeable. If `hold` ever grows a timeout the
reentrancy is still required -- a timeout would turn a permanent hang into a
periodic failure, which is not better.

## ADR-015 - The arm gates the account, not the word on the channel

**Decision.** Live trading is armed once, by the owner, and a route is refused
while it is off if **either** the channel's mode is `trading` **or** the account
the route resolves to is on a real venue. A demo destination is never gated.

**What was wrong.** The arm tested the mode alone. Mode is not a fact about an
account: it selects *which of the owner's two account slots to read*, and
nothing stops the monitoring slot from holding a live account -- the accounts
screen will put one there, and the resolver would then place real orders with
the arm switched off. The one control in this system whose entire job is to
stand between a signal and real money was keyed on a label rather than on the
money.

`resolve_route` therefore takes the ids of the owner's live accounts, read in
the same transaction that resolves the route. Unknown counts as live: an empty
set from a failed lookup is indistinguishable from "everything here is demo", so
the mode test still stands on its own and the two together fail closed.

**Why refuse rather than downgrade.** A trading channel with the arm off routes
nowhere at all -- not to the demo account, which is the tempting answer.
Quietly sending a trade somewhere other than where the owner pointed it produces
fills they did not ask for on an account they were not watching, and the next
signal from that channel would do the same, silently, for as long as the arm
stayed off. Nothing happening is legible, and the refusal names the switch.

**Why the demo half matters as much.** The client's requirement was explicit and
it is two-sided: channels bound for the live account must do *nothing* while the
arm is off, and channels bound for the demo account must keep trading. An arm
that stopped everything would be a global pause, which is the kill switch, and
that already exists.

**What would change it.** A third environment -- a venue's own paper endpoint
treated as neither demo nor live -- would need the rule restated in terms of
"does this account hold real funds" rather than in terms of `Environment.LIVE`.

## ADR-016 - The venue decides the order shape, and the row follows it

**Decision.** At startup the adapter asks the venue which position mode the account is in
and shapes every order for the answer. The account row is corrected to match. The venue is
never changed to match the row.

**What was wrong.** `ExchangeAccount.position_mode` defaults to `oneway`. Nobody had reason
to change it. The client's BingX account was in hedge mode. `_mode_params()` sends
`{"hedged": True}` only when the adapter believes it is in hedge mode, ccxt derives
`positionSide` from that flag, and so every entry went out as `positionSide=BOTH` and came
back

    109400  In the Hedge mode, the 'PositionSide' field can only be set to LONG or SHORT

The bot announced "order registered" from the row it had just written, and the venue had
refused it. Not one order was ever placed. `check_alignment` has asked the venue this exact
question since phase 2 -- from an operator script only. Nothing on the path a signal takes
had ever asked.

**Why adopt rather than refuse or align.** Refusing leaves the owner with a bot that does
nothing over a setting they cannot see. Aligning the venue is an edit to somebody's exchange
account made as a side effect of connecting to it, and BingX refuses it outright while a
position is open. Shaping the order the way the venue expects is the only one of the three
that is both correct immediately and safe.

**Why the row is corrected too.** The adapter adopting in memory is what makes trading work;
writing it down is what stops the Mini App showing a mode the account is not in, and stops
the next boot making the same wrong assumption before the adapter has asked. It is written
once, and the adapter stops reporting the disagreement afterwards -- a permanent warning
about something already fixed is a warning that stops being read.

**Why a rejection mid-run does not retry.** If the mode is changed on the venue while the
process is up, the first order after the change is refused; the mode is re-read and adopted,
and that order is **not** re-sent. A `createOrder` that failed may still have reached the
matching engine, and re-sending it is how one signal becomes two positions. One lost signal
is the whole price of self-healing here.

**What would change it.** A venue that reports no position mode at all. The adopt step is
gated on the capability and degrades to the declared value, which is where this started.

---

## ADR-017 - A tiered signal is one trade per entry rung

**Date:** 2026-09-29. **Status:** accepted, from the client through the intermediary.

**Decision.** Under the `ladder` entry mode, a signal listing two or more entry
prices becomes one *trade per rung*, each with the signal's own stop and targets
and its allocation share of the risk budget (66/33 by default). `first_only` and
`average` keep their meanings -- one trade. The rung lives on the trade row as
`entry_seq`, and both uniqueness constraints carry it: the same rung of the same
signal can never open twice, while two rungs of one signal can hold two open
trades.

**Why.** The client's reading of a two-entry signal, given 2026-09-29: "trade it
once with entry 1, once with entry 2." The leg-ladder this replaces also placed
both rungs, but as legs of one position sharing one average entry, one stop and
one ladder -- and the client tested per-entry exits and found them missing.

**Why the gates judge the signal, not its rungs.** The exposure counts exclude
the deciding signal's own rows: rung 2 of a signal must not be denied because
rung 1 is already open -- that would make every tiered signal trade half of
itself and report the other half as "position already open", which is the exact
failure shape this round was fixing. The per-symbol cap therefore counts
*signals holding positions*, and a tiered signal occupies one slot in it.

**Cost.** In hedge mode the venue nets same-side positions into one bucket, so N
rungs are N trade rows over one venue position. Everything row-driven (fills,
trailing, closes) is per-trade and stays correct; the reconciler's
position-matching is keyed on `(symbol, side)` and will not adopt or force-close
a rung the other rung legitimately holds. `first_only` remains the default for a
new profile, and the aggressive template sets 2 per symbol for exactly this.

## ADR-018 - Parallel same-symbol positions are an owner switch, not an index

**Date:** 2026-09-29. **Status:** accepted, from the client: "similar signals
should be tradeable, and it must be configurable -- general and per channel."

**Decision.** `allow_parallel_same_symbol` on `owner_defaults` (the default) and
`channel` (the override, NULL = inherit), resolved through the existing routing
chain. Off: a similar signal (same account, symbol, side) is refused with
`position_already_open` -- today's behaviour. On: the slot rule is relaxed and
the other caps still bind, notably `max_open_positions_per_symbol`, which now
has a row on the gates sheet and sits in both templates. When that cap is 1 the
denial names the knob, because a switch that appears to do nothing is reported
as a broken feature.

**Why not keep it in the database index.** `uq_trade_open_slot` used to make a
second active trade per (account, symbol, side) impossible. That conflated two
rules: "the same signal cannot open twice" (a race, database territory) and "a
similar signal may not open at all" (policy, owner territory). The index keeps
the first -- now keyed by rung -- and hands the second to the gates where it can
be configured, explained, and denied with a reason.

**Cost.** With the switch on, two same-side positions net into one venue
position, as in ADR-017. Off, nothing changes for anyone who never asked for
this.

**Amendment, same day.** The first cut kept the per-symbol cap binding over the
switch, with the denial naming the knob -- and the client flipped the switch and
watched the trade refused anyway. A switch whose effect depends on a second
knob nobody mentioned is a control that reports what it did not do. The switch
now overrides the per-symbol cap for the parallel case; the TOTAL cap
(`max_open_positions`) still binds either way, and the per-symbol cap governs
whenever the switch is off. Also fixed the reason the switch itself appeared to
revert in the Mini App: `OwnerDefaultsOut` did not carry the new field, so the
POST persisted while the next GET hid it from the client.

---

## ADR-019 - A rung the market has already crossed is taken at the market

**Date:** 2026-10-17. **Status:** accepted, from a production incident -- trade
568 on the live-tracking demo account.

**What was wrong.** An ETC short had sat open since 2026-10-14 and its bracket
was only placed when the reconciler got to the wedged entry, on 2026-10-17
05:08 UTC -- by then the market was already below rung one, ``tp1@8.034``. BingX
refuses a take-profit trigger that is not lower than the current price for a
short (110414), and the refusal is absolute: there is no moment when that
trigger could rest. The convergence planned purely from rows and knew none of
this, so it re-minted the doomed trigger on every ~30 s sweep -- 353 rejected
order rows, ids 3032..3209 -- and enqueued one identical `order_failed`
Telegram alert per sweep (`dedupe_key=None`), for hours. The position was fine
(a stop covered it); the plumbing was not.

**Decision.** Three parts, all in the convergence:

1. **Read the mark when there is something to place.** A rung the price is
   already through is closed at the market: a reduce-only close attached to the
   rung's leg, the closer's own ack/verify/refresh idiom, so P&L, reports and
   the owner's news come from the ordinary fill machinery. A crossed rung is a
   target the market reached while nothing was resting on it; booking it at the
   mark is at least as good as the target it aimed at. After any take the
   ladder is re-derived by the next sweep -- re-planning inside the call that
   just moved the quantity it plans against is cleverness that keeps bugs.
   A crossed **stop** uses the same rule without a second thought: a swept stop
   is protection, and protection cannot wait for a price that will not come.
2. **The gate is the entry.** Only a rung beyond the position's *actual*
   average entry in the profitable direction is a target. A fill can travel
   past the plan -- the expiry chase, a market order in a fast tape -- and
   leave rungs on the loss side of what was really opened; taking those would
   flatten, instantly and at a loss, a trade the owner chose to open. The
   suite caught this: the closer's expiry-chase test went red when the first
   cut booked the chased trade shut. Those rungs stay on the ordinary path,
   whatever the venue then says.
3. **One alert per combination of failed legs, not one per sweep.** The
   failures still go to `report.failed` at full detail on the rows and in the
   payload, but the outbox enqueue now carries
   `dedupe_key=order_failed:{trade}:{labels}`. The owner hears a *new* failing
   leg at once; the same refusal repeated every sweep is finally silent, which
   is what "the bot is retrying" means before the operator has even seen it.

**Why the mark read is cheap here.** One public `mark_price` per converging
sync -- only when legs need sending, which is rare (a fill, an amend, a trail).
Healthy accounts pay nothing. The judge is the mark, the same price stops
trigger against; BingX's own check may read the last price at arrival, so a
level within a tick can still be refused once, alert once, and the next sweep
re-derives.

**Why market-close rather than re-anchoring the trigger below the mark.** An
anchored trigger would rest near the current price, fill a moment later --
economically the same -- but it breaks the convergence's own book: the resting
trigger no longer matches the leg's planned level, so every sweep compares and
replaces it, and it holds the plan responsible for numbers it never planned.
The market close is one call, converges, and reports through the exit paths
that already exist.

**Cost.** The audit grows by one rejected short-lived row per failed *take*
attempt while the venue is unreachable (deduplicated for Telegram, not for
rows) -- notifications done, bookkeeping intentionally kept so the operator can
see the retell. Nothing else pays rent.

---

## ADR-020 - The owner row is the tenant, and the repository is the lock

**Decision.** `owner` remains the tenant table. Every tenant-owned table carries
`owner_id`, every repository inherits `OwnerScopedRepository`, and API dependencies
create a unit of work with `factory.for_owner(claims.owner_id)`. A request never
selects a tenant from a body or query value.

**Why.** The source already had `owner_id` and a scoped repository base; it bound the
factory once at startup because there was one owner. Multi-tenancy is therefore a
composition change, not a schema rewrite. The repository constructor is the one place
that can be enforced mechanically, and the AST/metadata tests make a missing filter a
build failure.

**Cost.** Every background component needs a tenant-bound factory, and a cross-tenant
admin read must be a separate, named repository. The admin billing repository is that
exception.

---

## ADR-021 - Each user connects their own Telegram account

**Decision.** A user completes phone + code + optional 2FA in the Mini App. The resulting
Telethon `StringSession` is encrypted with AES-GCM under the master key, bound to the
owner and session row, and supervised by one listener per active tenant.

**Why.** The product reads the channels a subscriber is actually a member of, including
private paid channels. A shared platform userbot cannot see those. Bot-as-admin only
works for channels the user owns. The session string is a credential, so it is encrypted,
never returned, and revocable.

**Cost.** One Telethon client per active user (memory and connection count), a
five-minute in-memory login flow, and a supervisor that must restart and cap sessions.
`TELEGRAM_MAX_SESSIONS` and `MAX_ACTIVE_TENANTS` bound the process.

---

## ADR-022 - MT5 runs on a hosted Wine terminal, not an EA

**Decision.** The platform runs one MetaTrader 5 terminal and one Python worker per MT5
account under Wine. The worker uses the official `MetaTrader5` package, polls a command
queue and reports results. There is no EA and no user-installed connector. MetaAPI is the
planned v1.1 scale-out path.

**Why the EA was removed.** An EA only runs while the subscriber's machine (or their own
VPS) is on, which contradicts the product requirement. It also shifts installation and
uptime to a non-technical user.

**Why not MetaAPI in v1.** It is per-account cost, a foreign payment dependency and an
extra custody boundary. Hosting our own terminal keeps the credential inside our
encrypted database and gives lower latency to an Iranian broker.

**Cost.** The platform stores an MT5 trading password (encrypted, row-bound) and owns
Wine lifecycle, one prefix per account (400-900 MB RAM, 1-2 GB disk), terminal upgrades
and a bridge host. A netting account is refused; v1 supports hedging only, one TP per
position, and no trigger-order ladder.

---

## ADR-023 - A subscription gates entries, never protection

**Decision.** The executor asks for `Entitlements.can_trade` before opening a new
position. The bracket manager, watchdog, reconciler, closer and manual close do not read
the subscription. The reaper expires stale rows and wakes the tenant supervisor.

**Why.** A billing state must never remove a stop from a live position. An expired user
keeps the venue-held protection, can close, and can read history; only new entries stop.

**Cost.** A tenant runtime stays alive briefly after expiry so an operator can still
close a position. The supervisor's admission list is deliberately separate from the
trading gate.

---

## ADR-024 - The hub and the outbox are keyed by tenant

**Decision.** `Hub` keeps one sequence counter, one bounded history and one subscriber
set per owner. `NotificationOutbox` rows already carry `owner_id`; each tenant runtime
runs its own dispatcher and Telegram transport to that user's chat.

**Why.** A global sequence would let one user infer another's activity, and a global
socket would deliver another tenant's fills. The outbox row is the durable copy; the
socket is the live view of the same event.

**Cost.** More dispatcher loops (one per tenant) and per-chat rate limiting instead of
one global limiter.

---

## ADR-025 - The platform composes tenant runtimes in one process

**Decision.** `PlatformApplication` owns the API, bot, subscription reaper and a
`TenantSupervisor`. The supervisor reconciles an admitted tenant list every 15 seconds
and starts/stops a `TenantRuntime` per owner. The runtime owns that tenant's adapter
pool, listener, parser, executor, reconciler, watchdog, closer and outbox.

**Why not a process per tenant.** It multiplies memory and deployment complexity before
there is evidence it is needed. The runtime boundary is explicit, so it can become a
process boundary later without changing the domain or the adapter contracts.

**Cost.** One process hosts every active tenant's memory; a blocking call in one runtime
can still affect the others. The existing `blockbuster` tests and event-loop lag alarm
remain mandatory. `MAX_ACTIVE_TENANTS` caps the process, and a second deployment can
shard by owner once measured.

---

## ADR-026 - The gates follow the venue of the account they route to

**Date:** 2026-12-07. **Status:** accepted, from the owner: exchange accounts should get crypto-optimised gates and broker accounts forex-optimised gates, both for the defaults and per channel.

**Decision.** The gates sheet derives its venue from the account the channel (or the default route) points at. A broker account labels a fixed quantity in lots, raises the leverage ceiling to 1:500, hides the multi-target ladder, says USD rather than USDT, and offers forex starter postures; an exchange account keeps the crypto ladder and its own postures. The profile stays one row: the executor forces `tp_count=1` for an MT5 route, so a shared default cannot make the terminal hold a ladder it does not have. Templates carry a venue and the client shows only the matching set.

**Why.** A single owner profile is shared by every channel, so baking two value sets into the database would need a profile per venue and would silently fork the rules the owner edits. The venue belongs to the account, not to the rules; the screen adapts the ranges and units, and execution enforces what the terminal can actually hold.

**Cost.** Changing a route from an exchange to a broker reinterprets `fixed_qty` (coin units become lots) and hides the ladder, so the sheet must be opened and read after such a change. The execution override is deliberate: a broker profile that says three targets still opens one.
