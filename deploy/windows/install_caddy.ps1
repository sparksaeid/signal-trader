<#
.SYNOPSIS
    Install Caddy as a Windows service: TLS for the Mini App.

.DESCRIPTION
    Run from an elevated PowerShell, from the repository root:

        .\deploy\windows\install_caddy.ps1

    Downloads Caddy, fills in the ACME contact address, validates the config,
    registers it as a service and opens 80 and 443. Safe to run twice.

    Telegram's Mini App webview requires HTTPS. This is what provides it once
    the development tunnel goes away, and it terminates TLS in front of the
    application on :8080 -- one origin, which is why there is no CORS anywhere
    in this project.

.NOTES
    TLS 1.2 HAS TO BE FORCED BEFORE THE DOWNLOAD.

    .NET on Server 2016 negotiates TLS 1.0 by default. Every modern download
    host refuses that, and the failure surfaces as

        The request was aborted: Could not create SSL/TLS secure channel.

    which reads like a firewall problem and is not one. This already cost an
    afternoon on this box. The Python side is unaffected -- it bundles its own
    OpenSSL -- so this is a PowerShell problem only, and only here.

    Port 80 must stay reachable. Let's Encrypt's HTTP-01 challenge uses it, and
    it is also how Caddy redirects to HTTPS. Closing it after the certificate is
    issued breaks renewal ninety days later, which is a failure nobody is
    watching for.
#>

[CmdletBinding()]
param(
    [string]$Root = "C:\sst",
    [string]$CaddyDir = "C:\caddy",
    [string]$ServiceName = "caddy",
    [string]$NssmExe = "C:\nssm\nssm.exe",
    # Let's Encrypt sends expiry warnings here if renewal ever stops working.
    # Asked for rather than defaulted: a certificate that quietly stops renewing
    # takes the Mini App down with it, and nobody reads mail sent to example.com.
    [string]$Email = ""
)

$ErrorActionPreference = "Stop"
function Step($text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Warn($text) { Write-Host "  ! $text" -ForegroundColor Yellow }

if (-not ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()
        ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this from an elevated PowerShell -- it creates a service and firewall rules."
}

$caddyfileSource = Join-Path $PSScriptRoot "Caddyfile"
if (-not (Test-Path $caddyfileSource)) { throw "No Caddyfile beside this script." }

# ------------------------------------------------------------------ the email
if (-not $Email) {
    $Email = Read-Host "ACME contact email (Let's Encrypt expiry warnings go here)"
}
if ($Email -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$' -or $Email -like "*example.com") {
    throw "That is not an address anybody reads. Pass -Email you@yourdomain."
}

# --------------------------------------------------------------------- caddy
Step "Caddy"
New-Item -ItemType Directory -Force -Path $CaddyDir | Out-Null
$caddyExe = Join-Path $CaddyDir "caddy.exe"

if (Test-Path $caddyExe) {
    Warn "already at $caddyExe; leaving it alone"
} else {
    # See the note at the top. This line is the difference between a download
    # and forty minutes of debugging a firewall that was never the problem.
    [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

    $url = "https://caddyserver.com/api/download?os=windows&arch=amd64"
    Step "downloading from caddyserver.com"
    try {
        # A single static binary, not a zip: nothing to extract, nothing to
        # leave behind on the next upgrade.
        Invoke-WebRequest -Uri $url -OutFile $caddyExe -UseBasicParsing
    } catch {
        throw @"
Could not download Caddy: $($_.Exception.Message)

If this is an SSL/TLS channel error, the TLS 1.2 line above did not take
effect -- check that this session has not been downgraded by policy.

Otherwise fetch it by hand on another machine, from
  https://github.com/caddyserver/caddy/releases
and put caddy.exe at $caddyExe, then run this script again.
"@
    }
    if ((Get-Item $caddyExe).Length -lt 1MB) {
        Remove-Item $caddyExe -Force
        throw "The download was too small to be Caddy -- probably an error page. Try again."
    }
}

& $caddyExe version

# ----------------------------------------------------------------- the config
Step "Caddyfile"
$target = Join-Path $CaddyDir "Caddyfile"
$config = Get-Content $caddyfileSource -Raw
$config = $config -replace 'email\s+admin@example\.com', "email $Email"
if ($config -match 'example\.com') {
    Warn "the Caddyfile still mentions example.com somewhere -- check it by hand"
}
Set-Content -Path $target -Value $config -Encoding utf8

# The log directory the Caddyfile writes into. Caddy will not create it, and
# the service fails to start with a message about a path rather than a config.
New-Item -ItemType Directory -Force -Path (Join-Path $Root "logs") | Out-Null

# Validated before anything is registered, so a typo is a message here rather
# than a service that flaps and a Mini App that never loads.
Step "validating"
& $caddyExe validate --config $target
if ($LASTEXITCODE -ne 0) { throw "The Caddyfile did not validate. Nothing was installed." }

# --------------------------------------------------------------------- service
Step "Windows service '$ServiceName'"
if (-not (Test-Path $NssmExe)) {
    throw "NSSM is not at $NssmExe. See install.ps1 for where to get it."
}

$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existing) {
    Warn "service exists; stopping it to reconfigure"
    & $NssmExe stop $ServiceName | Out-Null
} else {
    & $NssmExe install $ServiceName $caddyExe "run" "--config" $target
}

& $NssmExe set $ServiceName AppDirectory $CaddyDir
& $NssmExe set $ServiceName DisplayName "Caddy (TLS for the Mini App)"
& $NssmExe set $ServiceName Start SERVICE_AUTO_START
# Caddy handles Ctrl+C and finishes in-flight requests. Same reasoning as the
# app's service, and a much shorter drain: nothing here holds an exchange order.
& $NssmExe set $ServiceName AppStopMethodSkip 6
& $NssmExe set $ServiceName AppStopMethodConsole 10000
& $NssmExe set $ServiceName AppExit Default Restart
& $NssmExe set $ServiceName AppRestartDelay 5000
& $NssmExe set $ServiceName AppStdout (Join-Path $Root "logs\caddy-service.log")
& $NssmExe set $ServiceName AppStderr (Join-Path $Root "logs\caddy-service.log")
& $NssmExe set $ServiceName AppRotateFiles 1
& $NssmExe set $ServiceName AppRotateOnline 1
& $NssmExe set $ServiceName AppRotateBytes 20971520

# ------------------------------------------------------------------- firewall
Step "Firewall: 80 and 443"
foreach ($rule in @(@{Name = "sst http"; Port = 80 }, @{Name = "sst https"; Port = 443 })) {
    if (-not (Get-NetFirewallRule -DisplayName $rule.Name -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName $rule.Name -Direction Inbound -Protocol TCP `
            -LocalPort $rule.Port -Action Allow | Out-Null
        Write-Host "    opened $($rule.Port)"
    } else {
        Write-Host "    $($rule.Port) already open"
    }
}

& $NssmExe start $ServiceName
Start-Sleep -Seconds 6
Get-Service -Name $ServiceName | Format-List Name, Status, StartType

Step "Done"
Write-Host @"

  The first certificate takes a few seconds. Watch it happen:

    Get-Content $Root\logs\caddy.log -Tail 20

  Then, from anywhere:

    [Net.ServicePointManager]::SecurityProtocol = 'Tls12'
    (Invoke-WebRequest https://shahpasand.duckdns.org/health -UseBasicParsing).Content

  If the certificate does not issue, port 80 is the usual reason: Let's Encrypt
  reaches it from outside, so the provider's own firewall matters as much as
  this one.
"@
