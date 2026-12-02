<#
.SYNOPSIS
    Check the install, one line per thing that can be wrong.

.DESCRIPTION
        .\deploy\windows\verify.ps1

    Every check is something that has actually gone wrong on a deployment of
    this system, or something whose failure is silent until it matters. Read the
    FAIL lines top to bottom: the earlier ones cause the later ones.

    Safe to run at any point, including half way through the install. Checks
    that cannot pass yet say so rather than failing.

.NOTES
    This does not test the stop signal. That one has to be done by hand and
    watched -- see the end of README.md -- because what it proves is that the
    drain finished, and only the log can say that.
#>

# NOTE: nothing below may assign to a variable whose name matches one of these,
# in any casing. PowerShell variables are case-insensitive and a typed parameter
# carries its constraint, so `$root = <object>` silently becomes a string and
# takes $Root with it. That cost an evening on a check that was reporting a
# healthy deployment as broken.
[CmdletBinding()]
param(
    [string]$Root = "C:\sst",
    [string]$Domain = "shahpasand.duckdns.org"
)

# Not $ErrorActionPreference = Stop: this script's whole job is to keep going
# and report, so a failed check must not end the run.
$script:pass = 0
$script:fail = 0
$script:skip = 0

function Ok($text) { Write-Host "  PASS  $text" -ForegroundColor Green; $script:pass++ }
function No($text, $why = "") {
    Write-Host "  FAIL  $text" -ForegroundColor Red
    if ($why) { Write-Host "        $why" -ForegroundColor DarkGray }
    $script:fail++
}
function Skip($text, $why = "") {
    Write-Host "  ----  $text" -ForegroundColor DarkGray
    if ($why) { Write-Host "        $why" -ForegroundColor DarkGray }
    $script:skip++
}
function Section($text) { Write-Host "`n$text" -ForegroundColor Cyan }

# .NET talks TLS 1.0 by default on this box and every check below that leaves
# the machine would fail for the wrong reason.
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

# ------------------------------------------------------------------- the files
Section "Files"
if (Test-Path (Join-Path $Root "pyproject.toml")) { Ok "repository at $Root" }
else { No "no repository at $Root" "extract the archive so that $Root\pyproject.toml exists" }

if (Test-Path (Join-Path $Root ".venv\Scripts\python.exe")) { Ok "virtualenv" }
else { No "no virtualenv" "cd $Root; uv sync --locked --no-dev" }

$envFile = Join-Path $Root ".env"
if (Test-Path $envFile) { Ok ".env" }
else { No "no .env" "uv run --no-dev python scripts\init_env.py" }

# The one gitignored thing that has to travel. Without it the API answers every
# call correctly and the Mini App is a blank page.
if (Test-Path (Join-Path $Root "src\api\static\miniapp\index.html")) { Ok "Mini App bundle" }
else {
    No "the Mini App bundle is missing" `
        "the API will work and the app will be blank. Rebuild it and re-package: see package.ps1"
}

# ------------------------------------------------------------------- settings
Section "Settings"
if (Test-Path $envFile) {
    $envText = Get-Content $envFile -Raw

    if ($envText -match '(?m)^APP_ENV=prod\s*$') { Ok "APP_ENV=prod" }
    else { No "APP_ENV is not prod" }

    if ($envText -match '(?m)^PROXY__ENABLED=false\s*$') { Ok "proxy off" }
    else { No "PROXY__ENABLED is not false" "the proxy is for the censored dev network, not this box" }

    if ($envText -match "(?m)^PUBLIC_BASE_URL=https://$([regex]::Escape($Domain))\s*$") {
        Ok "PUBLIC_BASE_URL"
    } else { No "PUBLIC_BASE_URL is not https://$Domain" "BotFather and Caddy must agree with it" }

    if ($envText -match '(?m)^SST_MASTER_KEY=.+$') { Ok "master key present" }
    else { No "no SST_MASTER_KEY" "nothing can decrypt an exchange credential without it" }

    if ($envText -match '(?m)^TRADING__LIVE_ENABLED=true\s*$') {
        Write-Host "  NOTE  live trading is ENABLED" -ForegroundColor Yellow
    }

    $python = Join-Path $Root ".venv\Scripts\python.exe"
    if (Test-Path $python) {
        Push-Location $Root
        $missing = & $python "scripts\init_env.py" "--check" 2>&1 | Out-String
        Pop-Location
        if ($missing -match "Every value") { Ok "every value needed for a full boot" }
        elseif ($missing -match "TELETHON_SESSION_STRING" -and ($missing -split "`n" | Where-Object { $_ -match '^\s{2}[A-Z]' }).Count -eq 1) {
            Skip "Telethon session not created yet" "expected until scripts\login_telethon.py has run"
        } else { No "settings incomplete" ($missing.Trim()) }
    }
} else { Skip "settings checks" "no .env yet" }

# ------------------------------------------------------------------- database
Section "Database"
$pg = Get-Service -Name "postgresql*" -ErrorAction SilentlyContinue
if ($pg -and $pg.Status -eq "Running") { Ok "PostgreSQL running" }
elseif ($pg) { No "PostgreSQL is $($pg.Status)" "Start-Service $($pg.Name)" }
else { Skip "PostgreSQL service not found" "installed under a different name?" }

# --------------------------------------------------------------------- service
Section "Services"
foreach ($name in @("sst", "caddy")) {
    $svc = Get-Service -Name $name -ErrorAction SilentlyContinue
    if (-not $svc) {
        $how = if ($name -eq "sst") { ".\deploy\windows\install.ps1 -Root $Root" }
        else { ".\deploy\windows\install_caddy.ps1" }
        No "service '$name' is not installed" $how
    } elseif ($svc.Status -eq "Running") {
        Ok "service '$name' running"
        if ($svc.StartType -ne "Automatic") {
            No "'$name' will not start after a reboot" "StartType is $($svc.StartType)"
        }
    } else { No "service '$name' is $($svc.Status)" "Get-Content $Root\logs\$name.log -Tail 40" }
}

# ------------------------------------------------------------------- endpoints
Section "Answers"
function Probe($label, $url, [switch]$AllowFail) {
    try {
        $response = Invoke-WebRequest $url -UseBasicParsing -TimeoutSec 10
        Ok "$label ($($response.StatusCode))"
        return $response.Content
    } catch {
        # /health/ready answers 503 by design and names what is missing, so the
        # body is the interesting part either way.
        $stream = $_.Exception.Response
        if ($stream -and $AllowFail) {
            $body = (New-Object IO.StreamReader($stream.GetResponseStream())).ReadToEnd()
            Skip "$label answered $([int]$stream.StatusCode)" $body
            return $body
        }
        No "$label did not answer" $_.Exception.Message
        return $null
    }
}

Probe "app /health" "http://localhost:8080/health" | Out-Null
Probe "app /health/ready" "http://localhost:8080/health/ready" -AllowFail | Out-Null

# Loopback only, deliberately: the scrape carries position counts, realised P&L
# and channel names. If this answers from outside, something is misconfigured.
try {
    $metrics = (Invoke-WebRequest "http://127.0.0.1:9090/metrics" -UseBasicParsing -TimeoutSec 10).Content
    if ($metrics -match "sst_positions_unprotected") { Ok "metrics exporter" }
    else { No "metrics answered without the expected series" }
} catch { No "metrics exporter did not answer" "METRICS_ENABLED=true?" }

Section "From outside"
$public = Probe "https://$Domain/health" "https://$Domain/health"
if ($public) {
    # The Mini App is the point of the TLS. An origin that serves the API and
    # 404s the bundle is an origin Telegram will open to a blank screen.
    # $page, not $root: PowerShell variable names are case-insensitive, so
    # `$root = ...` here IS the `[string]$Root` parameter above. The type
    # constraint then coerces the response object to its string form, which
    # leaves `.Content` empty -- so this check reported a perfectly healthy
    # Mini App as broken, and destroyed $Root for the backup check further down.
    # See the note in the param block.
    try {
        $page = Invoke-WebRequest "https://$Domain/" -UseBasicParsing -TimeoutSec 10
        $html = [string]$page.Content

        # The bundle's own markup rather than "some HTML": a Caddy error page
        # or a directory listing would satisfy anything looser.
        $isApp = $html -match '<div id="root">'
        $hasScript = $html -match '<script type="module"[^>]+src="(/assets/[^"]+)"'

        if ($isApp -and $hasScript) {
            $asset = $Matches[1]
            Ok "Mini App served over HTTPS"

            # The failure this check exists for. index.html loads, its script
            # 404s, and Telegram opens a blank screen -- which the HTML alone
            # cannot tell you, because the HTML is fine in that case.
            try {
                $js = Invoke-WebRequest "https://$Domain$asset" -UseBasicParsing -TimeoutSec 15
                if ($js.StatusCode -eq 200) { Ok "its JavaScript loads" }
                else { No "the bundle answered $($js.StatusCode)" $asset }
            } catch {
                No "the Mini App's JavaScript does not load" `
                    "$asset -- Telegram would open this to a blank screen"
            }
        } else {
            No "the root served something that is not the Mini App"
        }
    } catch { No "the Mini App did not load over HTTPS" $_.Exception.Message }
}

# ---------------------------------------------------------------------- backup
Section "Backups"
$task = Get-ScheduledTask -TaskName "sst-backup" -ErrorAction SilentlyContinue
if ($task) { Ok "nightly backup task" }
else { No "no nightly backup task" "install.ps1 registers it" }

$backups = Get-ChildItem (Join-Path $Root "backups\sst-*.dump") -ErrorAction SilentlyContinue
if ($backups) { Ok "$($backups.Count) backup(s), newest $((($backups | Sort-Object LastWriteTime)[-1]).LastWriteTime)" }
else { Skip "no backups yet" "the first runs at 03:30" }

# ----------------------------------------------------------------------- done
Write-Host ""
Write-Host ("  {0} passed, {1} failed, {2} not applicable yet" -f $script:pass, $script:fail, $script:skip)
Write-Host ""
if ($script:fail -eq 0) {
    Write-Host "  Everything checkable passed." -ForegroundColor Green
    Write-Host "  One thing is left and it cannot be automated: stop the service once" -ForegroundColor Green
    Write-Host "  and confirm the log says app.shutting_down then app.stopped." -ForegroundColor Green
    Write-Host ""
    Write-Host "    Stop-Service sst; Get-Content $Root\logs\sst.log -Tail 30"
} else {
    Write-Host "  Fix the earlier failures first -- they cause the later ones." -ForegroundColor Yellow
}
Write-Host ""
exit ($(if ($script:fail -gt 0) { 1 } else { 0 }))
