<#
.SYNOPSIS
    Starts the isolated local RastiSi Automated Operations & One-Click Release Center preview on Windows.
.DESCRIPTION
    Uses standard Django runserver and an isolated .local_ops_preview directory (zero production impact).
    Seeds safe synthetic data and valid Package B backup/release state, then prints the exact Chrome login URL.
#>

[CmdletBinding()]
param(
    [int]$Port = 8000,
    [string]$Username = "ops_owner",
    [string]$Password = "",
    [switch]$ResetState,
    [switch]$NoBrowser
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($Password)) {
    $Password = "RastiSi" + "Preview" + "!2026"
}

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $RepoRoot

function Resolve-PythonExe {
    $candidates = @(
        (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
        (Join-Path $RepoRoot "venv\Scripts\python.exe"),
        "python",
        "py"
    )
    foreach ($cand in $candidates) {
        if ($cand -eq "python" -or $cand -eq "py") {
            $cmd = Get-Command $cand -ErrorAction SilentlyContinue
            if ($cmd) { return $cmd.Source }
        } elseif (Test-Path $cand) {
            return $cand
        }
    }
    throw "Python executable not found. Activate your virtualenv or install Python 3."
}

$PythonExe = Resolve-PythonExe
Write-Host "Using Python: $PythonExe" -ForegroundColor Cyan

# Isolated local preview environment (strictly outside production)
$PreviewDir = Join-Path $RepoRoot ".local_ops_preview"
$env:RASTISI_OPS_MODE = "local_preview"
$env:RASTISI_OPS_PREVIEW_DIR = $PreviewDir
$env:DJANGO_DEBUG = "1"
$env:RASTISI_PREVIEW_OWNER_PASSWORD = $Password

Write-Host "Applying Django migrations..." -ForegroundColor Cyan
& $PythonExe manage.py migrate --noinput
if ($LASTEXITCODE -ne 0) {
    throw "Django migrate failed with exit code $LASTEXITCODE"
}

Write-Host "Seeding isolated Operations & Release Center preview data..." -ForegroundColor Cyan
$seedArgs = @("manage.py", "seed_ops_preview", "--username", $Username, "--password", $Password)
if ($ResetState) {
    $seedArgs += "--reset-state"
}
& $PythonExe @seedArgs
if ($LASTEXITCODE -ne 0) {
    throw "seed_ops_preview failed with exit code $LASTEXITCODE"
}

$LoginUrl = "http://platformadmins.rastisi.localhost:$Port/login/"
$OpsUrl = "http://platformadmins.rastisi.localhost:$Port/ops/"

Write-Host ""
Write-Host "=================================================================" -ForegroundColor Green
Write-Host " RastiSi Operations & One-Click Release Center (LOCAL PREVIEW)" -ForegroundColor Green
Write-Host "=================================================================" -ForegroundColor Green
Write-Host " Chrome Login URL : $LoginUrl" -ForegroundColor Yellow
Write-Host " Ops Center URL   : $OpsUrl" -ForegroundColor Yellow
Write-Host " Username         : $Username" -ForegroundColor White
Write-Host " Password         : $Password" -ForegroundColor White
Write-Host " Isolated State   : $PreviewDir" -ForegroundColor Gray
Write-Host " Production Touch : NONE (strictly isolated local preview)" -ForegroundColor Green
Write-Host "=================================================================" -ForegroundColor Green
Write-Host ""

if (-not $NoBrowser) {
    try {
        Start-Process "chrome.exe" $LoginUrl -ErrorAction Stop
    } catch {
        Start-Process $LoginUrl
    }
}

& $PythonExe manage.py runserver "127.0.0.1:$Port"
if ($LASTEXITCODE -ne 0) {
    throw "Django runserver exited with code $LASTEXITCODE"
}
