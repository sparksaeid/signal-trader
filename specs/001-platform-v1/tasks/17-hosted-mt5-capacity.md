# 17 - A hosted MT5 account that cannot start says why

Short, deployment-scoped task from the owner's report on 2026-12-12: adding the
real Aron account failed after roughly two and a half minutes with no useful
error, and the account disappeared.

## Root cause

The hosted agent runs `MT5_MAX_HOSTED_ACCOUNTS=2`. Both slots were held by
connected demo links (the owner's `link-4` and Hamid's `link-6`). The new link
stayed `pending`, because the agent's capacity branch silently `continue`d
without starting a terminal or reporting anything. The add-account endpoint
waits 150 seconds for `CONNECTED`, then deletes the account and answers with
`CONFLICT` ("this conflicts with the current state"), so the owner saw neither
the capacity limit nor the link that caused it. A login failure had the same
shape: the worker wrote the broker's reason to `worker.log`, exited, and the
core only knew "the terminal did not log in".

## Tasks

- [x] T1701 **The agent reports capacity.** When a link cannot be admitted, the
  agent posts `DEGRADED` with `host_capacity_reached` once, instead of leaving it
  `pending`; a freed slot admits it on a later tick. The startup log names the
  configured capacity.
- [x] T1702 **The worker reports a refused login.** Before exiting, it posts the
  broker's reason (password redacted) to the link status endpoint, so the
  reason survives the process and reaches the API.
- [x] T1703 **The add-account wait stops on a final answer.** A `DEGRADED` link
  carrying an error ends the wait immediately; the localized Mini App message
  names the capacity limit or the broker's reason instead of the generic
  `CONFLICT` sentence.
- [x] T1704 **Raise the VPS host to three slots** after a clean restart and
  verify the demo links and the new live account can coexist within the host's
  memory. This is deployment configuration, not a code default.
- [x] T1705 **Add the real Aron account and prove it.** `pending` ->
  `provisioning` -> `connected`, balance/leverage snapshot and health. No live
  trade is placed as part of this acceptance.

## Acceptance

- Adding a hosted account beyond the configured capacity fails in seconds with
  a Persian sentence naming the host limit, and leaves no account row.
- A wrong server or password surfaces the worker's reason in the Mini App.
- A queued link starts automatically once a slot frees.
- Existing connected links keep heartbeating across the agent restart.
- `ruff`, `mypy`, full `pytest`, Mini App typecheck/tests/build pass.

## Evidence

Unit tests pin the agent's one-time capacity report and the early stop on a
degraded link with a reason. Live evidence is recorded in
`specs/001-platform-v1/verification.md` after deployment.

Deployed 2026-12-12: VPS at `edaa780` / package 1.4.2, image
`sha256:2ad4872d93bfb939c4ffbe54dbf232366b071b4df2811cadad73ddcafddbe845`,
readiness 200. The agent was restarted with `MT5_MAX_HOSTED_ACCOUNTS=3` and
logged `capacity=3`; `link-4` and `link-6` reconnected. Memory after the restart
was 2.3 GB used / 1.6 GB available with 0.7 GB swap. `link-9` and `link-10` are
pre-cloned from the template (the copy takes ~6 s) so the retry does not pay it.

T1705 done on 2026-12-12: the owner re-entered the credentials and account 9
(`111344`, `AronMarkets-MT5`, live) connected at 08:22 UTC. `mt5_link` 9 is
`connected`; the account snapshot holds balance/equity `10.66 USD`, leverage
`100`, open positions `0`; `exchange_account.health_status` is `healthy` and
`last_seen_at` advances every heartbeat. No live trade was placed. The card
initially showed `0` from an initialization-time sample; task 18 corrects that.
