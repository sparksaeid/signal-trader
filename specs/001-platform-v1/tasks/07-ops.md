# Tasks 07 - Runtime, routing and operations

**Feature**: `001-platform-v1`

- [ ] T701 Split the composition root into `PlatformApplication` and `TenantRuntime`.
- [ ] T702 Add `TenantSupervisor` with start/stop, isolation, tenant cap and health.
- [ ] T703 Make the outbox dispatcher resolve the owner's chat and language.
- [ ] T704 Make the WebSocket hub per-owner and test isolation.
- [ ] T705 Make the bot multi-user: authorize, show subscription state, route commands.
- [ ] T706 Add per-tenant log context and bounded metrics labels.
- [ ] T707 Add `/health/ready` checks for database, master key, plans and tenant capacity.
- [ ] T708 Add Docker image, Compose, Caddy example and systemd unit.
- [ ] T709 Rewrite `RUNBOOK.md` for multi-tenant operations, restore and incidents.
- [ ] T710 Add a nightly backup script with checksum and restore instructions.
