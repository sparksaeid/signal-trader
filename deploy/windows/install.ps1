<#
.SYNOPSIS
    Install the trader as a Windows service on the VPS.

.DESCRIPTION
    Windows Server 2016, 2 GB of RAM, one core, and no WSL2 -- so the Linux
    containers this repository builds cannot run here. Everything is native:
    Python from uv, PostgreSQL installed on the box, the app as a service, and
    Task Scheduler in place of cron.

    Run from an elevated PowerShell, from the repository root:

        .\deploy\windows\install.ps1 -Root C:\sst

    It is safe to run twice. Each step checks before it acts.

.NOTES
    THE STOP SIGNAL IS THE WHOLE REASON THIS USES NSSM.

    Every safety property in this system depends on a clean shutdown. An
    in-flight createOrder runs inside Lifecycle.shield, and Application.shutdown
    waits up to twenty seconds for it to finish. If the process is killed
    instead, the venue may still fill that order while we are gone -- an
    untracked live position, which is the worst outcome this codebase can
    produce.

    Windows has no SIGTERM. A service is stopped with SERVICE_CONTROL_STOP, and
    a plain wrapper answers it by calling TerminateProcess, which no drain
    survives. NSSM is configured below to send a real console CTRL+C first and
    to wait 30000 ms before escalating -- longer than the 20-second drain
    deadline, on purpose, so the ordering is: Ctrl+C, drain, flush the outbox,
    close sessions, exit. src/runtime/application.py already installs a Windows
    handler for that signal.

    Do not replace NSSM with `sc.exe create` on the python executable. It works,
    it looks identical, and it kills the process.
#>

[CmdletBinding()]
param(
    [string]$Root = "C:\sst",
    [string]$ServiceName = "sst",
    [string]$NssmExe = "C:\nssm\nssm.exe",
    [switch]$SkipService
)

$ErrorActionPreference = "Stop"

function Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Warn($text) { Write-Host "  ! $text" -ForegroundColor Yellow }

if (-not ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()
        ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from an elevated PowerShell -- it creates a service and a scheduled task."
}

# --------------------------------------------------------------------- python
Step "Python 3.11"
# The box has 3.12; this project pins >=3.11,<3.12. uv fetches the right one
# rather than anyone uninstalling what is already there.
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv is not installed. Install it first: https://astral.sh/uv"
}
Push-Location $Root
try {
    uv python install 3.11
    Step "Dependencies (locked, no dev group)"
    uv sync --locked --no-dev
} finally {
    Pop-Location
}

# ------------------------------------------------------------------ database
Step "Database migrations"
Push-Location $Root
try {
    # --no-dev, and it is not decoration. `uv run` re-syncs before it runs, and
    # without this it undoes the line above: pytest, mypy, ruff, testcontainers
    # and blockbuster all land on a 2 GB box that will never run a test. Caught
    # by watching a clean install pull 33 extra packages at this step.
    uv run --no-dev alembic upgrade head
} finally {
    Pop-Location
}

# ------------------------------------------------------------------- service
if (-not $SkipService) {
    Step "Windows service '$ServiceName'"
    if (-not (Test-Path $NssmExe)) {
        throw @"
NSSM is not at $NssmExe.
Download it from https://nssm.cc/download, unzip win64\nssm.exe there, and re-run.
Read the note at the top of this file before substituting sc.exe -- the
difference is whether an in-flight order gets to finish.
"@
    }

    $venvPython = Join-Path $Root ".venv\Scripts\python.exe"
    if (-not (Test-Path $venvPython)) { throw "No virtualenv at $venvPython -- did uv sync run?" }

    $existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($existing) {
        Warn "service exists; stopping it to reconfigure"
        & $NssmExe stop $ServiceName | Out-Null
    } else {
        & $NssmExe install $ServiceName $venvPython "-m" "src"
    }

    & $NssmExe set $ServiceName AppDirectory $Root
    & $NssmExe set $ServiceName DisplayName "Shahpasand Signal Trader"
    & $NssmExe set $ServiceName Description "Telegram signal ingestion and risk-managed execution on BingX."
    & $NssmExe set $ServiceName Start SERVICE_AUTO_START

    # --- the stop signal. Read the note at the top before changing any of it.
    #
    # AppStopMethodSkip is a bitmask of methods NOT to try: 1 = console Ctrl+C,
    # 2 = WM_CLOSE, 4 = WM_QUIT, 8 = TerminateProcess. Skipping 6 (2 + 4) leaves
    # Ctrl+C first and TerminateProcess as the last resort. The two window
    # messages are skipped because this is a console process that ignores them,
    # and every second spent posting them is a second off the drain.
    #
    # TerminateProcess is deliberately left armed. A drain that never finishes
    # would otherwise make the service unstoppable, and "cannot stop the trading
    # bot" is its own emergency.
    & $NssmExe set $ServiceName AppStopMethodSkip 6
    # Longer than Application.shutdown's 20-second drain deadline, on purpose,
    # so the drain finishes rather than being raced by the service manager.
    & $NssmExe set $ServiceName AppStopMethodConsole 30000

    # Restart on crash, with a delay so a crash loop does not spin the disk.
    & $NssmExe set $ServiceName AppExit Default Restart
    & $NssmExe set $ServiceName AppRestartDelay 15000
    # A restart that comes straight back up and trades has learned nothing --
    # but the kill switch lives in the database and survives, so a supervised
    # restart is safe here. See Application._on_critical_failure.

    $logDir = Join-Path $Root "logs"
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    & $NssmExe set $ServiceName AppStdout (Join-Path $logDir "sst.log")
    & $NssmExe set $ServiceName AppStderr (Join-Path $logDir "sst.log")
    & $NssmExe set $ServiceName AppRotateFiles 1
    & $NssmExe set $ServiceName AppRotateOnline 1
    # 20 MB, so 14.5 GB of disk is never eaten by a log.
    & $NssmExe set $ServiceName AppRotateBytes 20971520

    & $NssmExe start $ServiceName
    Start-Sleep -Seconds 5
    Get-Service -Name $ServiceName | Format-List Name, Status, StartType
}

# ------------------------------------------------------------------- backups
Step "Nightly backup task"
# Task Scheduler, because Windows Server has no cron. -WakeToRun is deliberately
# not set: a box that is asleep has bigger problems than a missed dump, and the
# retention window is two weeks.
$taskName = "sst-backup"
$action = New-ScheduledTaskAction `
    -Execute (Join-Path $Root ".venv\Scripts\python.exe") `
    -Argument "scripts\backup.py" `
    -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -Daily -At 3:30am
$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopOnIdleEnd `
    -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Settings $settings -RunLevel Highest -User "SYSTEM" -Force | Out-Null
Write-Host "    $taskName registered for 03:30 daily"

# -------------------------------------------------------- windows update
Step "Windows Update reboot window"
Warn @"
This box reboots for updates. A reboot mid-trade is survivable -- the reconciler
agrees with the venue at startup before anything trades, and the kill switch is
in the database -- but an unattended one at an unknown hour is not something to
leave to chance.

Set a maintenance window under Settings > Windows Update > Active hours, or:
  New-ItemProperty -Path 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU' ``
      -Name NoAutoRebootWithLoggedOnUsers -Value 1 -PropertyType DWord -Force

The service is SERVICE_AUTO_START, so it comes back on its own either way.
"@

Step "Done"
Write-Host @"
Next:
  1. Check it is alive:      curl.exe http://localhost:8080/health
  2. Check it is ready:      curl.exe http://localhost:8080/health/ready
  3. Check the metrics:      curl.exe http://127.0.0.1:9090/metrics
  4. Rehearse a restore:     uv run --no-dev python scripts\restore.py
  5. Front it with Caddy:    deploy\windows\Caddyfile

Logs: $Root\logs\sst.log
"@
