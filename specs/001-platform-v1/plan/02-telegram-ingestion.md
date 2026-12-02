# Plan 02 - Per-user Telegram ingestion

**Feature**: `001-platform-v1`

## Session lifecycle

```
user -> POST /telegram/login/start(phone)
     <- login_id (in memory, 5 min)
user -> POST /telegram/login/verify(login_id, code, password?)
     -> Telethon sign_in
     -> encrypt StringSession
     -> insert telegram_session(status=CONNECTED)
     -> supervisor notified
```

The login client is a short-lived `TelegramClient` with a `StringSession()`. It is not
the listener. Pending logins live in a process-local dictionary keyed by an opaque id;
they are never written to the database. A restart loses pending logins, which is safe.

The session string is encrypted with `SecretBox` using the owner id and session row id as
AAD. The API never returns it.

## Listener supervision

`TelegramSessionSupervisor` reconciles every 15 seconds (and on an explicit wake event):

1. Read active users with a `CONNECTED` session and an entitlement that allows ingestion.
2. For each, ensure a `UserListener` task exists.
3. For users removed, disabled, suspended or over the tenant cap, cancel the task and
   close the client.
4. A listener that dies is restarted with backoff; three consecutive failures mark the
   session `ERROR` and notify the user.

`UserListener` is the refactored single-owner listener:

- One `TelegramClient` per user, built from the decrypted session string.
- `refresh_watched` filters `channel.owner_id == user.id`.
- `catch_up=False` and the 10-minute staleness guard stay.
- `NewMessage` and `MessageEdited` handlers insert `raw_message` with the user's id.
- The listener never parses, sizes or trades.

## Channel discovery

`GET /telegram/channels` uses the user's client to list dialogs of kind channel/group and
returns id, title, username and whether it is enabled. `POST /channels` accepts a chat id
or username, resolves it through the user's client, stores `access_hash`, and creates the
owner-scoped row. `PATCH /channels/{id}` changes mode, routing and parser hints.

A channel is unique per owner by `tg_chat_id`, as today. Two users may watch the same
channel independently, each with their own listener and their own messages. This is
intentional isolation, not duplication to optimize in v1.

## Slot budgeting

`TELEGRAM_MAX_SESSIONS` bounds concurrent listener clients. The supervisor starts users
in priority order (active subscription first, oldest last seen next). A user over the cap
sees `session_queued` in the UI and receives a notification when started.

## Risks and mitigations

- Telegram may challenge a login (code, 2FA, device confirmation). Surface the provider
  message and let the user retry; never retry automatically.
- A session string is a full account credential. Encrypt, never log, revoke on demand.
- A user's account can be banned or logged out. Mark the session `ERROR`, stop the
  listener and ask the user to reconnect. Never delete their history.
