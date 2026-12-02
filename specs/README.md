# Signal Trader specifications

Every agent starts with [AGENTS](../AGENTS.md), the
[constitution](../.specify/memory/constitution.md) and [current state](state.json).

## Current feature

[001 Platform v1](001-platform-v1/spec.md) is the baseline release: multi-tenant
identity, subscriptions, per-user Telegram ingestion, BingX and MetaTrader 5 execution,
and the Shahpasand Mini App adapted for many users.

Read in this order:

1. [Specification](001-platform-v1/spec.md)
2. [Clarifications](001-platform-v1/clarifications.md)
3. [Plan index](001-platform-v1/plan/00-system-context.md) and the numbered plan files
4. [Data model](001-platform-v1/data-model/00-overview.md)
5. [Contracts](001-platform-v1/contracts/tenancy.md)
6. [Tasks](001-platform-v1/tasks/00-foundation.md)
7. [Verification](001-platform-v1/verification.md)
8. [Quickstart](001-platform-v1/quickstart.md)

## Documentation authority

All active product documentation lives in these Spec Kit artifacts. `README.md` is the
project entry point; `DECISIONS.md` is the durable architecture decision log; `RUNBOOK.md`
is the operating procedure. Do not create parallel topic books or handoff documents.

Feature artifacts own approved behavior, design, tasks and evidence. Historical source
material belongs in Git history, not in the working tree. The original single-owner
project is a reference only and is never modified from this repository.
