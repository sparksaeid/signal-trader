# Tasks 02 - Telegram ingestion

**Feature**: `001-platform-v1`

- [x] T201 Add `TelegramSessionRepository` and encrypted session round-trip tests.
- [x] T202 Implement login start/verify with an in-memory pending store and rate limits.
- [x] T203 Add session status, revoke and channel-discovery endpoints.
- [x] T204 Refactor `TelethonListener` into an owner-scoped `UserListener`.
- [x] T205 Add `TelegramSessionSupervisor` with start/stop/restart and a tenant cap.
- [x] T206 Add channel add/resolve with `access_hash` and duplicate handling.
- [ ] T207 Add tests: revoked session, wrong owner, code never logged, listener restart.
- [x] T208 Add the Telegram login and channel picker UI.
