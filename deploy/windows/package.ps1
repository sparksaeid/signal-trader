# Build the archive that goes to the VPS.
#
#   pwsh -File deploy\windows\package.ps1
#   pwsh -File deploy\windows\package.ps1 -Out D:\transfer\sst.zip
#
# WHY A SCRIPT AND NOT "ZIP THE FOLDER". Two of the exclusions below are not
# obvious and both are the kind of mistake you only make once:
#
#   .env holds live API keys and a session string. The VPS gets a *new* master
#   key and its own .env written on the box, so copying this one would move
#   real credentials onto a machine over a channel nobody chose, for no reason.
#
#   src\api\static\miniapp is gitignored but MUST travel. It is the built Mini
#   App, and the server serves it from there. Without it the bot answers every
#   API call correctly and shows a blank page, which is a confusing thing to
#   debug at midnight on somebody else's server.
#
# .venv and node_modules are excluded because they are platform-specific and
# large; the VPS builds its own with `uv sync`. That is step 1 on the box.

[CmdletBinding()]
param(
    # Where to write the archive. Defaults beside the repo, not inside it.
    [string]$Out = "",
    # Skip the built-bundle check. Only for packaging a server-only box.
    [switch]$NoMiniapp
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

if (-not $Out) {
    $stamp = Get-Date -Format 'yyyyMMdd-HHmm'
    $Out = Join-Path (Split-Path $root -Parent) "sst-$stamp.zip"
}

# The bundle is the one thing that is ignored by git and still has to travel.
# Checked before anything is copied, so the failure is instant and says what to
# run rather than arriving as a blank page on the server.
$bundle = Join-Path $root 'src\api\static\miniapp\index.html'
if (-not $NoMiniapp -and -not (Test-Path $bundle)) {
    throw @"
The Mini App is not built, so this archive would serve a blank page.

  cd miniapp
  npm ci
  npm run build

Then run this script again. (Or pass -NoMiniapp if this box really is
API-only.)
"@
}

# Copied to a staging folder rather than filtered during compression, because
# Compress-Archive has no exclude and -Path with a big -Exclude list silently
# drops directories rather than their contents.
$stage = Join-Path ([System.IO.Path]::GetTempPath()) ("sst-package-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage -Force | Out-Null

# Anything whose full path contains one of these is left behind. Secrets first,
# then things the server rebuilds, then noise.
$skip = @(
    '\.env',                    # live credentials. The VPS writes its own.
    '\.git\',                   # history is not needed to run it
    # Agent tooling, and -- the reason this line exists -- the git worktrees it
    # keeps under `.claude\worktrees\`. A worktree's `.git` is a *file*, not a
    # directory, so the pattern above walks straight past it and the entire
    # second checkout is copied: 357 of 1125 entries in the archive built
    # before this, a whole divergent copy of the repo at whatever commit that
    # session was on, unpacked next to the real one on the production box.
    '\.claude\',
    '\.venv\',                  # platform-specific; `uv sync` rebuilds it
    '\node_modules\',           # ditto, and enormous
    '\backups\',                # database dumps
    '\corpus\',                 # real channel messages
    '__pycache__',
    '\.pytest_cache\',
    '\.mypy_cache\',
    '\.ruff_cache\',
    '\.vitest\',
    '\htmlcov\',
    '.dump',
    '.session'
)

Write-Host "==> staging from $root"
$copied = 0
Get-ChildItem -Path $root -Recurse -File -Force | ForEach-Object {
    $full = $_.FullName
    foreach ($pattern in $skip) {
        if ($full -like "*$pattern*") { return }
    }
    $relative = $full.Substring($root.Length).TrimStart('\')
    $target = Join-Path $stage $relative
    $parent = Split-Path $target -Parent
    if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
    Copy-Item -LiteralPath $full -Destination $target
    $script:copied++
}
Write-Host "    $copied files"

# Belt and braces. If a .env ever gets past the filter above, this is the line
# that catches it before the archive leaves the machine.
$leaked = Get-ChildItem -Path $stage -Recurse -File -Force |
    Where-Object { $_.Name -eq '.env' -or $_.Name -like '*.session' -or $_.Extension -eq '.dump' }
if ($leaked) {
    Remove-Item -Recurse -Force $stage
    throw "refusing to package: $($leaked[0].Name) was staged. Fix the skip list."
}

if (Test-Path $Out) { Remove-Item -Force $Out }
Write-Host "==> compressing to $Out"
Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $Out -CompressionLevel Optimal
Remove-Item -Recurse -Force $stage

$mb = [math]::Round((Get-Item $Out).Length / 1MB, 1)
Write-Host ""
Write-Host "    $Out  ($mb MB)" -ForegroundColor Green
Write-Host ""
Write-Host "    Copy it to the VPS and unzip to C:\sst, then:"
Write-Host "      cd C:\sst"
Write-Host "      uv sync --locked --no-dev"
