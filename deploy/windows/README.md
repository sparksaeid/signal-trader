# Deploying on Windows Server 2016

The client's VPS, measured 2026-09-01:

| | |
|---|---|
| OS | Windows Server 2016 Standard, build 14393 |
| CPU | 1 logical processor |
| RAM | 2 GB |
| Free disk | 14.5 GB on C: |
| WSL | not present |
| Docker | not installed |
| Python | 3.12 (this project needs 3.11) |

**This is why there is no Docker here.** Server 2016 can run Windows containers,
not Linux ones — LCOW was experimental and is gone, and WSL2 needs build 18362
or newer. The `docker/` directory in this repository builds a Linux image and
cannot run on this box. Everything below is native.

Three consequences that are not cosmetic:

- **No `systemd`.** The service is NSSM, and the reason is the stop signal —
  see the note at the top of `install.ps1`. Do not substitute `sc.exe`.
- **No `cron`.** Backups run from Task Scheduler.
- **Python 3.11 is fetched by `uv`.** The 3.12 already installed is left alone.

---

## Before anything is installed

Two questions are still open and both change the outcome:

1. ~~**Is BingX reachable?**~~ **Confirmed 2026-09-01: yes, HTTP 200.** So
   `PROXY__ENABLED=false` is correct for this box, and the IP can be allowlisted
   on the API key.

   Two things went wrong getting that answer, and both matter more than the
   answer did:

   **There is no `curl.exe` on this box.** Windows only started shipping curl in
   Windows 10 1803 / Server 2019. Every check below uses `Invoke-WebRequest`.

   **PowerShell here defaults to TLS 1.0.** .NET on Server 2016 does not enable
   TLS 1.2 by default, so an `Invoke-WebRequest` to any modern host fails with
   *"Could not create SSL/TLS secure channel"* — which reads exactly like an
   outage or a block, and is neither. Force it first:

   ```powershell
   [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
   (Invoke-WebRequest -Uri "https://open-api.bingx.com/openApi/swap/v2/server/time" -UseBasicParsing).StatusCode
   ```

   **This does not affect the bot.** Python on Windows uses its own bundled
   OpenSSL, not the Windows SChannel stack that `ServicePointManager` configures,
   so `httpx` and `aiohttp` negotiate TLS 1.2/1.3 regardless. It affects
   PowerShell, .NET and anything using SChannel — which is to say, the
   diagnostics, not the application. Do not let a failed `Invoke-WebRequest`
   convince anybody the venue is unreachable.

   To make it permanent for the session profile:

   ```powershell
   New-ItemProperty -Path 'HKLM:\SOFTWARE\Microsoft\.NETFramework\v4.0.30319' `
       -Name SchUseStrongCrypto -Value 1 -PropertyType DWord -Force
   ```

2. **2 GB and one core is the binding constraint.** It fits, but not with room
   to spare: Windows Server takes ~1 GB at rest, PostgreSQL another 200–400 MB
   untuned, and this process 250–450 MB once `ccxt` has loaded BingX's markets.
   **Ask the client to bump it to 4 GB / 2 vCPU.** It is usually a small monthly
   difference and it removes a whole class of problem — including the one where
   the event-loop lag alarm fires because the box is swapping rather than
   because the code is wrong.

   If it stays at 2 GB, the tuning below is not optional.

**Windows Server 2016 leaves extended support on 12 January 2027.** After that
it stops receiving security patches while holding exchange API keys and a
Telethon session that is equivalent to the client's Telegram account. Raise it
with them now, not in December.

---

## Getting the code onto the box

There is no git remote, and the built Mini App is gitignored, so this is a file
copy rather than a clone -- and two of the details matter enough to be a script:

```powershell
# on the development machine
cd miniapp; npm ci; npm run build; cd ..
.\deploy\windows\package.ps1
```

That writes `sst-<date>.zip` next to the repository. It **includes**
`srcpi\static\miniapp` -- gitignored, but the server serves the Mini App from
there, and without it the API answers every call correctly and shows a blank
page. It **excludes** `.env`: the VPS gets a fresh master key and its own
`.env`, so copying the development one would move live credentials onto the box
for no reason. The script refuses to package if a `.env` or a session file ever
gets past its filter.

Copy the zip to the server (RDP clipboard, or a drive share) and extract it to
`C:\sst`, so that `C:\sst\pyproject.toml` exists. Then:

```powershell
cd C:\sst
uv sync --locked --no-dev
```

`.python-version` pins 3.11, so `uv` fetches it rather than using the 3.12 that
is already on the box. `--no-dev` keeps pytest, mypy and testcontainers off a
machine that will never run them; every `uv run` below repeats it for the same
reason, because `uv run` re-syncs and would otherwise put them back.

## The order

Everything below, in one list. Each line is either a script or a thing only a
person can do; nothing here needs the archive rebuilt once it has been
extracted.

| # | Do | Why it is where it is |
|---|---|---|
| 1 | Extract to `C:\sst`, `uv sync --locked --no-dev` | Nothing runs without it |
| 2 | `scripts\init_env.py` | Everything below reads `.env` |
| 3 | `scripts\set_llm_key.py` | The parser needs a provider |
| 4 | `alembic upgrade head`, `scripts\seed.py` | Tables before rows |
| 5 | `scripts\login_telethon.py` | Interactive; needs the phone code |
| 6 | `scriptsdd_exchange_account.py` | Needs the master key from 2 |
| 7 | `scripts\channels.py` | Needs the Telethon session from 5 |
| 8 | `install.ps1` | Registers the service; needs 2 and 4 |
| 9 | `install_caddy.ps1` | TLS; needs 8 listening on 8080 |
| 10 | BotFather: set the Mini App URL | Needs 9 to be serving HTTPS |
| 11 | `verify.ps1` | Checks 1-10 |
| 12 | `Stop-Service sst`, read the log | The one thing only this box can prove |

## Install

From an elevated PowerShell, with the repository at `C:\sst`:

```powershell
.\deploy\windows\install.ps1 -Root C:\sst
```

It installs Python 3.11 through `uv`, syncs the locked dependencies, runs the
migrations, registers the service, and schedules the nightly backup. Running it
twice is safe.

### PostgreSQL, tuned for 2 GB

Install PostgreSQL 16 for Windows, then in `postgresql.conf`:

```conf
# Every backend on Windows is a process, not a thread. The application pools up
# to 15 connections by default (pool_size 10 + max_overflow 5); on one core that
# is more concurrency than there is anything to do with, and each one costs
# memory that the app needs more.
max_connections = 20
shared_buffers = 128MB
effective_cache_size = 512MB
work_mem = 4MB
maintenance_work_mem = 64MB

# The disk is 14.5 GB and this is a single-owner system. A WAL that can grow to
# the default ceiling is a WAL that can fill it.
max_wal_size = 1GB
min_wal_size = 128MB

# Report boundaries must not be locale-dependent.
timezone = 'UTC'
log_timezone = 'UTC'
```

And lower the application's own pool to match, in `.env`:

```
DATABASE__POOL_SIZE=5
DATABASE__MAX_OVERFLOW=2
```

### Production `.env`

```powershell
uv run --no-dev python scripts\init_env.py
```

It reads `.env.example`, keeps every comment in it, generates the three values
that should be random -- `SST_MASTER_KEY`, `JWT_SECRET`,
`TELEGRAM_WEBHOOK_SECRET` -- and asks only for what a person knows: the owner's
Telegram id, the bot token and username, the `api_id`/`api_hash`, the database
password and the public origin. Secrets are read with `getpass`, so none of them
reach the screen, the shell history or the process list.

It also sets what a production box differs on: `APP_ENV=prod`, `LOG_FORMAT=json`,
`PROXY__ENABLED=false` (BingX answers this box directly), a pool of 5 rather
than 15 for one core, and `TRADING__LIVE_ENABLED=false`, which stays false until
somebody decides otherwise rather than as a step in an install.

**Back up `SST_MASTER_KEY` somewhere other than this server.** Open `.env`, find
the line, copy it into a password manager. The script deliberately does not
print it: this terminal is likely an RDP session, and a key that scrolls past is
a key that ends up pasted somewhere. If it is lost, every stored exchange
credential must be entered again.

**It refuses to overwrite an existing `.env`.** Doing so would mint a new master
key over the old one and turn every stored credential into undecryptable
ciphertext. Edit the file by hand to change a value.

At any point, ask what is still missing:

```powershell
uv run --no-dev python scripts\init_env.py --check
```

Before `login_telethon.py` has run, that correctly reports
`TELETHON_SESSION_STRING` and nothing else.

`METRICS_HOST` defaults to `127.0.0.1` and should stay there. See the end of the
`Caddyfile` for why.

### Firewall

```powershell
New-NetFirewallRule -DisplayName "sst http"  -Direction Inbound -Protocol TCP -LocalPort 80  -Action Allow
New-NetFirewallRule -DisplayName "sst https" -Direction Inbound -Protocol TCP -LocalPort 443 -Action Allow
```

Nothing else. PostgreSQL (5432), the application (8080) and the metrics exporter
(9090) are all reached through loopback or through Caddy, and none of the three
should be answerable from the internet.

### TLS, in front of it

```powershell
.\deploy\windows\install_caddy.ps1
```

Downloads Caddy, writes the ACME contact address into the config, validates it,
registers the service and opens 80 and 443. It forces TLS 1.2 before the
download, which is not optional on this box -- .NET here negotiates 1.0, every
download host refuses that, and the failure reads as
`Could not create SSL/TLS secure channel`, which looks like a firewall problem
and is not one.

Port 80 has to stay open afterwards. The HTTP-01 challenge uses it, so closing
it once the certificate is issued breaks renewal ninety days later -- a failure
nobody is watching for.

---

## Verifying it

```powershell
.\deploy\windowserify.ps1
```

One line per thing that can be wrong, and every check is something that has
actually gone wrong on a deployment of this system or whose failure is silent
until it matters. Read the failures top to bottom: the earlier ones cause the
later ones. It is safe to run half way through the install -- checks that
cannot pass yet say so instead of failing.

It deliberately does not test the stop signal. That one has to be watched, for
the reason at the end of this file.

### By hand

No `curl.exe` on Server 2016 — these are the equivalents. Loopback needs no
TLS, so the 1.2 problem above does not apply here:

```powershell
(Invoke-WebRequest http://localhost:8080/health -UseBasicParsing).Content
(Invoke-WebRequest http://localhost:8080/health/ready -UseBasicParsing).Content
(Invoke-WebRequest http://127.0.0.1:9090/metrics -UseBasicParsing).Content -split "`n" |
    Select-String '^sst_positions|^sst_kill|^sst_outbox_dead'
Get-Service sst
Get-Content C:\sst\logs\sst.log -Tail 40
```

`/health/ready` answers 503 by design when it is not ready, and
`Invoke-WebRequest` throws on a non-200. To read the body either way:

```powershell
try { (Invoke-WebRequest http://localhost:8080/health/ready -UseBasicParsing).Content }
catch { (New-Object IO.StreamReader($_.Exception.Response.GetResponseStream())).ReadToEnd() }
```

It is not ready until the configuration is complete *and* the database answers.
It names what is missing; read `checks.config.missing_env`.

### The stop signal, which must be tested once

This is the one thing on this box worth proving by hand, because getting it
wrong is silent and expensive:

```powershell
Stop-Service sst
Get-Content C:\sst\logs\sst.log -Tail 20
```

The log must contain `app.shutting_down` and then `app.stopped`. If it jumps
straight from normal operation to nothing, the drain did not run — the process
was killed rather than signalled, and an order in flight at that moment could
have filled at the venue with nothing here to record it. Re-check
`AppStopMethodSkip` and `AppStopMethodConsole` in `install.ps1`.

---

## Backups

The nightly task runs `scripts/backup.py` at 03:30 and keeps fourteen days.

```powershell
uv run --no-dev python scripts\backup.py --list
uv run --no-dev python scripts\restore.py            # rehearsal, into sst_restore_check
```

The rehearsal restores into a scratch database, never the live one, so it is
safe to run on this box with positions open. Restoring over the real database
needs `--into sst --confirm sst`.

**`SST_MASTER_KEY` is not in the dump.** Every stored exchange credential is
ciphertext, which is what makes a stolen dump useless and equally makes a
restore useless without the key. Keep a copy somewhere that is not this VPS.
