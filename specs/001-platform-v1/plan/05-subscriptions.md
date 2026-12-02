# Plan 05 - Subscriptions and access

**Feature**: `001-platform-v1`

## Tables

- `subscription_plan`: code, name (fa/en), duration_days, price_usd, max_accounts,
  max_channels, is_trial, is_active.
- `subscription`: owner_id, plan_id, status, period_start, period_end, source
  (`TRIAL`, `ADMIN`, `PAYMENT`), note, created_by, canceled_at.
- `payment`: owner_id, subscription_id, amount, currency, method (`MANUAL`, `CRYPTO`),
  reference, received_at, recorded_by, note.

## Status

`TRIALING`, `ACTIVE`, `EXPIRED`, `SUSPENDED`, `CANCELED`.

The effective status is computed on read:

- `SUSPENDED` and `CANCELED` stay as stored.
- `TRIALING`/`ACTIVE` become `EXPIRED` when `period_end <= now`.
- No row means `NONE`.

A scheduled task flips stale rows once a minute and emits `subscription.expired` once
per row.

## Entitlements

```python
@dataclass(frozen=True)
class Entitlements:
    status: SubscriptionStatus
    period_end: datetime | None
    max_accounts: int
    max_channels: int
    can_trade: bool          # active/trialing
    can_read: bool           # always true for an authenticated active user
```

`can_trade` is false for `EXPIRED`, `SUSPENDED`, `CANCELED`, `NONE`. `can_read` is true so
a user can see history and renew.

## Enforcement

- `ExecutionWorker`/`Executor` receives the tenant's `Entitlements` provider and denies a
  new entry with `subscription_inactive` when `can_trade` is false.
- `BracketManager`, `Reconciler`, `Closer` and the watchdog do not check entitlements.
  Protection is never conditional on billing.
- The Telegram session supervisor stops ingestion for a non-trading subscription after a
  24-hour grace period. Messages already stored are still processed into signals but not
  traded; the denial reason is recorded.
- The API returns `402`-style `subscription_required` for mutation routes that open
  trading, and read-only routes keep working.

## Admin operations

- Create/edit a plan.
- Grant or extend a subscription for a user (with a note).
- Suspend or reactivate.
- Record a manual payment.
- List users with subscription status; search by Telegram id or username.
- Every mutation is audited and returns the new effective status.

## Trial

`TRIAL_DAYS` configures the trial. On first login, if no subscription exists and trials
are enabled, create a `TRIALING` subscription on the trial plan. A user who has ever had a
subscription does not get a second trial.

## Limits

The plan's `max_accounts` and `max_channels` are enforced on create. Existing rows above a
downgraded limit remain readable and manageable, but new rows are refused with a clear
message. Disabling, not deleting, is the way to get under the limit.
