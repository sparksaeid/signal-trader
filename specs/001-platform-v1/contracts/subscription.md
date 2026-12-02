# Contract - Subscriptions and entitlement

**Feature**: `001-platform-v1`

## GET /api/v1/subscriptions/plans

Public to authenticated users. Returns active plans with `code`, bilingual name,
`duration_days`, `price_usd`, limits and `is_trial`.

## GET /api/v1/subscriptions/me

Returns the effective subscription:

```json
{
  "status": "ACTIVE",
  "plan": {"code": "monthly", "name_fa": "...", "name_en": "Monthly"},
  "period_start": "...",
  "period_end": "...",
  "days_remaining": 18,
  "limits": {"max_accounts": 3, "max_channels": 10},
  "can_trade": true,
  "can_read": true
}
```

## POST /api/v1/admin/subscriptions

Request:

```json
{
  "owner_id": 12,
  "plan_code": "monthly",
  "action": "GRANT" | "EXTEND" | "SUSPEND" | "REACTIVATE" | "CANCEL",
  "note": "manual bank transfer 2026-12-02"
}
```

Rules:

- `GRANT` creates a new period from `max(now, current period_end)`.
- `EXTEND` adds the plan's duration to the current `period_end` (or now if expired).
- `SUSPEND` sets `SUSPENDED` and records the reason.
- `REACTIVATE` restores the previous status if the period has not ended, else starts a new
  period with the same plan.
- `CANCEL` sets `CANCELED` at the end of the current period.
- Every action writes an audit row with the admin id and the note.

## POST /api/v1/admin/payments

Request: `{owner_id, amount, currency, method, reference, received_at, note,
subscription_id?}`. A payment alone does not grant access; the admin must also grant or
extend. The UI offers both in one flow and records both.

## Enforcement points

| Action | Gate |
|---|---|
| Open a new trade | `entitlements.can_trade` |
| Modify/cancel/close a position | not gated |
| Place or amend a protective order | not gated |
| Reconcile, report, read history | not gated |
| Create a new channel/account above the limit | `limits` |
| Telegram login | allowed for any active user; listener starts only when `can_trade` or within the 24h grace |
| Admin routes | `role == ADMIN` |

## Errors

- `403 subscription_inactive` with `reason` and `period_end` when a new entry is refused.
- `409 plan_limit_reached` with the limit name when a create exceeds the plan.
- The UI renders the reason and a renewal path; it never silently disables a control.
