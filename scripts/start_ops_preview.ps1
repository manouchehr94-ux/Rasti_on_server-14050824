<#
.SYNOPSIS
    Safe, completely isolated Windows Owner Acceptance Preview launcher for RastiSi Operations Center.
.DESCRIPTION
    - Never modifies the owner's current Git branch, working tree, or existing database.
    - Uses a dedicated preview root (%LOCALAPPDATA%\RastiSiOpsPreview\runtime) marked with
      .rastisi-ops-preview-root, dedicated SQLite DB, isolated media/private/static/cache/logs,
      and dedicated shop_core.settings_ops_preview settings.
    - When -BundlePath is supplied (or rastisi-ops-release-center.bundle sits beside this script),
      materializes a separate detached Git worktree without touching the owner's checkout.
    - Reuses the existing Python virtual environment (zero dependency reinstallation).
    - Runs Django runserver with --noreload and prints the exact Chrome URL to open manually.
#>

[CmdletBinding()]
param(
    [string]$RepoPath = "",
    [string]$BundlePath = "",
    [string]$VenvPython = "",
    [string]$PreviewRoot = "",
    [int]$Port = 8000,
    [string]$Username = "ops_owner",
    [string]$PreviewPass = "",
    [switch]$ResetState
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($PreviewPass)) {
    $PreviewPass = "RastiSi" + "Preview" + "!2026"
}

$BaseAppDir = Join-Path $env:LOCALAPPDATA "RastiSiOpsPreview"
if ([string]::IsNullOrWhiteSpace($PreviewRoot)) {
    $PreviewRoot = Join-Path $BaseAppDir "runtime"
}

if ([string]::IsNullOrWhiteSpace($RepoPath)) {
    $RepoPath = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
} else {
    $RepoPath = (Resolve-Path $RepoPath).Path
}

if ([string]::IsNullOrWhiteSpace($BundlePath)) {
    $SiblingBundle = Join-Path $PSScriptRoot "rastisi-ops-release-center.bundle"
    if (Test-Path $SiblingBundle) {
        $BundlePath = (Resolve-Path $SiblingBundle).Path
    }
}

function Resolve-ExistingVenvPython {
    param([string]$SearchRoot, [string]$Explicit)
    if (-not [string]::IsNullOrWhiteSpace($Explicit)) {
        if (-not (Test-Path $Explicit)) { throw "Specified -VenvPython not found: $Explicit" }
        return (Resolve-Path $Explicit).Path
    }
    $candidates = @(
        (Join-Path $SearchRoot ".venv\Scripts\python.exe"),
        (Join-Path $SearchRoot "venv\Scripts\python.exe")
    )
    foreach ($cand in $candidates) {
        if (Test-Path $cand) { return (Resolve-Path $cand).Path }
    }
    $pyCmd = Get-Command "python" -ErrorAction SilentlyContinue
    if ($pyCmd) { return $pyCmd.Source }
    throw "No existing Python virtualenv found under $SearchRoot. Pass -VenvPython <path-to-python.exe>."
}

$PythonExe = Resolve-ExistingVenvPython -SearchRoot $RepoPath -Explicit $VenvPython
Write-Host "Using existing Python: $PythonExe" -ForegroundColor Cyan

# Determine code working directory: use a separate detached worktree if a bundle is provided
$AppWorkDir = $RepoPath
if (-not [string]::IsNullOrWhiteSpace($BundlePath)) {
    if (-not (Test-Path $BundlePath)) { throw "Bundle file not found: $BundlePath" }
    $WorktreeDir = Join-Path $BaseAppDir "worktree"
    New-Item -ItemType Directory -Force -Path $BaseAppDir | Out-Null

    Write-Host "Verifying incremental bundle without modifying current branch..." -ForegroundColor Cyan
    & git -C $RepoPath bundle verify $BundlePath
    if ($LASTEXITCODE -ne 0) { throw "git bundle verify failed with exit code $LASTEXITCODE" }

    $RefLine = (& git -C $RepoPath bundle list-heads $BundlePath | Select-Object -First 1)
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($RefLine)) {
        throw "Could not read ref from bundle $BundlePath"
    }
    $TargetSha = ($RefLine -split "\s+")[0].Trim()

    # Fetch bundle commit into local object store without touching any branch or working tree
    & git -C $RepoPath fetch --no-tags $BundlePath "refs/heads/gemini/package-b-verified-backup-sets"
    if ($LASTEXITCODE -ne 0) { throw "git fetch from bundle failed with exit code $LASTEXITCODE" }

    if (Test-Path $WorktreeDir) {
        Write-Host "Updating detached preview worktree to $TargetSha..." -ForegroundColor Cyan
        & git -C $WorktreeDir checkout --detach $TargetSha
        if ($LASTEXITCODE -ne 0) { throw "git checkout --detach in preview worktree failed" }
    } else {
        Write-Host "Creating separate detached preview worktree at $WorktreeDir..." -ForegroundColor Cyan
        & git -C $RepoPath worktree add --detach $WorktreeDir $TargetSha
        if ($LASTEXITCODE -ne 0) { throw "git worktree add --detach failed" }
    }
    $AppWorkDir = $WorktreeDir
}

# Prepare marked isolated preview runtime directory
$MarkerFile = Join-Path $PreviewRoot ".rastisi-ops-preview-root"
if ($ResetState) {
    if (Test-Path $PreviewRoot) {
        if (-not (Test-Path $MarkerFile)) {
            throw "Refusing -ResetState: $PreviewRoot is missing required marker file .rastisi-ops-preview-root"
        }
        Write-Host "Resetting marked isolated preview root: $PreviewRoot" -ForegroundColor Yellow
        Remove-Item -Recurse -Force -Path $PreviewRoot
    }
}

New-Item -ItemType Directory -Force -Path $PreviewRoot | Out-Null
Set-Content -Path $MarkerFile -Value "rastisi-ops-preview-isolated-root" -Encoding UTF8

# Strip any production / external DB environment variables so settings_ops_preview fails closed safely
foreach ($varName in @("DATABASE_URL", "REDIS_URL", "RASTISI_BACKUP_STATE_DIR", "RASTISI_RELEASE_STATE_DIR")) {
    Remove-Item "Env:$varName" -ErrorAction SilentlyContinue
}

$env:DJANGO_SETTINGS_MODULE = "shop_core.settings_ops_preview"
$env:RASTISI_OPS_MODE = "local_preview"
$env:RASTISI_OPS_PREVIEW_ROOT = (Resolve-Path $PreviewRoot).Path
$env:RASTISI_PREVIEW_OWNER_PASSWORD = $PreviewPass

Set-Location $AppWorkDir

Write-Host "Running migrations on isolated preview SQLite database..." -ForegroundColor Cyan
& $PythonExe manage.py migrate --noinput
if ($LASTEXITCODE -ne 0) { throw "Django migrate failed with exit code $LASTEXITCODE" }

Write-Host "Seeding synthetic local preview fixtures..." -ForegroundColor Cyan
$seedArgs = @("manage.py", "seed_ops_preview", "--username", $Username, "--password", $PreviewPass)
if ($ResetState) { $seedArgs += "--reset-state" }
& $PythonExe @seedArgs
if ($LASTEXITCODE -ne 0) { throw "seed_ops_preview failed with exit code $LASTEXITCODE" }

$LoginUrl = "http://platformadmins.rastisi.localhost:$Port/login/"
$OpsUrl = "http://platformadmins.rastisi.localhost:$Port/ops/"

Write-Host ""
Write-Host "========================================================================" -ForegroundColor Green
Write-Host " RastiSi Operations Center — ISOLATED LOCAL PREVIEW (SIMULATED DATA)" -ForegroundColor Green
Write-Host "========================================================================" -ForegroundColor Green
Write-Host " Open manually in Chrome : $LoginUrl" -ForegroundColor Yellow
Write-Host " Direct Ops Center URL   : $OpsUrl" -ForegroundColor Yellow
Write-Host " Preview Username        : $Username" -ForegroundColor White
Write-Host " Preview Credential      : $PreviewPass" -ForegroundColor White
Write-Host " Code Worktree (read)    : $AppWorkDir" -ForegroundColor Gray
Write-Host " Isolated Runtime Root   : $PreviewRoot" -ForegroundColor Gray
Write-Host " Dedicated SQLite DB     : $(Join-Path $PreviewRoot 'db.sqlite3')" -ForegroundColor Gray
Write-Host " Production / Dev DB     : UNTOUCHED (isolated settings_ops_preview)" -ForegroundColor Green
Write-Host "========================================================================" -ForegroundColor Green
Write-Host "Browser is NOT auto-launched. Copy/open the Chrome URL above manually." -ForegroundColor Cyan
Write-Host ""

& $PythonExe manage.py runserver "127.0.0.1:$Port" --noreload
if ($LASTEXITCODE -ne 0) { throw "Django runserver exited with code $LASTEXITCODE" }
