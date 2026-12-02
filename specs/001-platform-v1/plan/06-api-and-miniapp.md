# Plan 06 - API and Mini App

**Feature**: `001-platform-v1`

## API surface

Existing tenant routes keep their paths and gain tenant scoping from the token. New
routes:

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/auth/telegram` | Verify initData, upsert user, issue JWT |
| POST | `/api/v1/auth/refresh` | Slide a valid session |
| GET | `/api/v1/auth/me` | User, role, entitlements |
| POST | `/api/v1/telegram/login/start` | Send a Telegram code |
| POST | `/api/v1/telegram/login/verify` | Complete login with code/2FA |
| GET | `/api/v1/telegram/session` | Connection status |
| DELETE | `/api/v1/telegram/session` | Revoke and stop the listener |
| GET | `/api/v1/telegram/channels` | Dialogs visible to the user |
| GET | `/api/v1/subscriptions/plans` | Public plan list |
| GET | `/api/v1/subscriptions/me` | Current subscription |
| GET | `/api/v1/admin/users` | List/search users |
| PATCH | `/api/v1/admin/users/{id}` | Role/status change |
| POST | `/api/v1/admin/subscriptions` | Grant/extend/suspend |
| POST | `/api/v1/admin/payments` | Record a manual payment |
| GET | `/api/v1/admin/plans` | Plan management |
| POST | `/api/v1/accounts/{id}/ea-token` | Mint a one-time MT5 token |
| GET | `/api/v1/bridge/v1/accounts` | bridge worker inventory |
| POST | `/api/v1/bridge/v1/accounts/{id}/provision` | bridge gets credentials |
| POST | `/api/v1/bridge/v1/accounts/{id}/status` | bridge terminal health |
| GET | `/api/v1/bridge/v1/commands` | bridge long poll |
| POST | `/api/v1/bridge/v1/results` | bridge reports a result |
| POST | `/api/v1/bridge/v1/heartbeat` | bridge liveness and account snapshot |

## API rules

- Every response is tenant-shaped; no route returns a list without an owner filter.
- A request for another tenant's row returns 404, not 403.
- Errors use the existing `ApiError` envelope and bilingual messages.
- The bridge namespace uses token auth, not JWT, and is excluded from browser CORS logic.
- Rate limits: auth 10/min per IP, login 3/min per user, bridge 120/min per link.

## Mini App

The existing five tabs remain: Dashboard, Signals, Positions, Reports, Settings. Add:

- **Onboarding** (inside Settings): a checklist with Telegram connection, first channel,
  first account, risk review and arm. Each item links to its sheet.
- **Subscription** (Settings or a header badge): current plan, expiry, renewal instructions
  and a disabled "contact admin" action when expired.
- **Telegram sheet**: phone, code, 2FA, status, disconnect, channel picker.
- **Account sheet**: choose venue (BingX / MT5), API keys or bridge credential, label, environment.
- **Admin tab** (role-gated): users, plans, subscriptions, payments, audit.
- **MT5 status card**: link state, last heartbeat, terminal build, account currency,
  hedging check and a "bridge status" link.

## UI constraints

- Reuse the design tokens, `Sheet`, `HoldButton`, `Field`, `Segment`, `States`,
  `Skeleton`, `Toast` and the existing chart components.
- All new copy goes to `miniapp/src/shared/i18n/locales/{fa,en}.json`; no inline strings.
- RTL is the default; the layout must not break in LTR.
- A control that cannot act must be disabled with a reason, not silently do nothing.
- The admin tab is hidden for non-admins; the server still enforces the role.

## State

The client keeps the existing query/socket architecture. Add:

- `useEntitlements()` for plan status and limits.
- `useTelegramSession()` for login/status.
- `useAdmin()` behind the role gate.
- The socket reconnects with the current token and `since_seq`; an expired subscription
  does not close the socket, it only changes the write capabilities.
