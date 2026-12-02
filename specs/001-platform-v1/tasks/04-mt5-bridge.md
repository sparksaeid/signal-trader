# Tasks 04 - Hosted MT5 bridge

**Feature**: `001-platform-v1`

- [ ] T401 Add `mt5_link.mode`, encrypted `password_ct`, `wine_prefix` and the
  `PROVISIONING` state; remove every bridge credential field.
- [ ] T402 Add the MT5 account form fields (login, password, server) and encrypt the
  password with row-bound AAD.
- [ ] T403 Add the bridge-token API for listing, provisioning, status, commands,
  results and heartbeat.
- [ ] T404 Implement `bridge/agent.py`: claim, create a Wine prefix, start the
  terminal and one worker, restart with backoff and report health.
- [ ] T405 Implement `bridge/worker.py`: `MetaTrader5` command loop, idempotency
  journal, results and heartbeat.
- [ ] T406 Add a fake bridge transport and tests for idempotent repeat, expired
  command, duplicate poll and timeout -> UNKNOWN.
- [ ] T407 Add the MT5 account sheet with provisioning state and terminal health.
- [ ] T408 Document the Wine host requirements, capacity and broker latency check.
- [ ] T409 Add the manual demo acceptance script for Aron Groups on the hosted terminal.
- [ ] T410 Record the MetaAPI adapter as the v1.1 scale-out path; no v1 dependency.
