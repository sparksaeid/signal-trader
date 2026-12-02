# Clarifications

**Feature**: `001-platform-v1`
**Date**: 2026-12-02

## Owner decisions

| # | Question | Decision | Consequence |
|---|---|---|---|
| C-1 | How are a user's channels read? | Each user connects their own Telegram account with phone, code and optional 2FA. | One Telethon listener per active user; session strings encrypted at rest; a session supervisor is required. |
| C-2 | How is Aron Groups reached? | Version 1 hosts MetaTrader 5 terminals under Wine on the platform's Linux host. The user supplies login, password and server; the platform encrypts the password, starts one terminal per account and runs a preconfigured in-terminal connector. MetaAPI is deferred to a later version. | New encrypted MT5 credential, hosted terminal lifecycle, bridge agent and per-account Wine prefix. The bridge protocol is reused inside the hosted terminal. |
| C-3 | How is a subscription activated in v1? | Manually by an admin. | Plan, subscription and manual payment rows; no gateway integration. |
| C-4 | What is the UI language? | Exactly the Shahpasand Signal Trader UI: Persian-first bilingual, RTL, five tabs. | The existing design tokens and copy stay; new screens reuse them. |
| C-5 | Where does v1 run? | Docker on a Linux host. MT5 terminals run under Wine on a dedicated host (or sidecar) managed by the platform. | Core and database in Docker; a Wine bridge host runs one terminal per MT5 account; no MetaAPI dependency in v1. |
| C-6 | What does "everything English" mean? | Project documentation, specifications, code, comments, identifiers and commit messages are English. The product UI remains Persian-first bilingual. | Do not translate user-facing copy to English-only. |

## Derived decisions

- **D-1 Roles**: `USER` and `ADMIN`. The first Telegram id in `ADMIN_TELEGRAM_IDS` becomes
  an admin on login; role changes are audited.
- **D-2 Trial**: a new user receives a seven-day trial subscription unless the admin
  disables trials. The trial starts at first successful login.
- **D-3 MT5 scope**: v1 hosts MT5 terminals under Wine and supports a single take-profit per
  MT5 position and hedging accounts. A multi-target MT5 ladder is a documented later
  feature, because MT5 holds one TP per position.
- **D-3a MT5 custody**: v1 stores the MT5 login and an encrypted trading password because
  the platform runs the terminal. A user-installed EA on an always-on VPS is not part of
  v1. MetaAPI is the planned scale-out path, not a v1 dependency.
- **D-4 Venue gating**: a user must have an active subscription and an enabled, healthy
  account, and the global arm must be on before a live entry. Demo accounts are never
  blocked by the arm.
- **D-5 Suspension**: a suspended or expired subscription blocks new entries and stops
  the tenant's ingestion after a grace period; it never cancels protective orders.
- **D-6 Tenant cap**: `MAX_ACTIVE_TENANTS` bounds the number of supervised tenant
  runtimes in one process. Beyond it, the API accepts users but does not start their
  listeners until capacity is available, and the UI says so.
- **D-7 Telegram login**: login codes are held in memory for at most five minutes; a
  pending login is bound to the initiating user and is single-use.
- **D-8 Admin surface**: the Mini App shows an Admin tab only to admins; every admin
  route is also protected server-side.
- **D-9 Source project**: the original single-owner repository is read-only reference.
  This repository is a clean v1 with its own Git history.
- **D-10 Version**: the first release is `1.0.0`, tagged after all release gates in
  `verification.md` have evidence.

## Open questions

None blocking v1. The following are deferred and recorded in research:

- Whether Aron Groups offers a REST API that would remove the bridge worker requirement.
- Whether a future plan includes cloud-hosted MT5 terminals under Wine.
- Which online payment gateway (crypto or Iranian) is used after v1.
