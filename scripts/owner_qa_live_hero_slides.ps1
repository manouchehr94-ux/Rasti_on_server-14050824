<#
.SYNOPSIS
    RastiSi Local Owner QA Launcher for RS-HERO-001 & RS-HERO-002
    (Clickable Hero Slides & Independent Live Content Publication)

.DESCRIPTION
    Starts a fully isolated local Django instance under $env:TEMP\rastisi-live-hero-qa:
      - Isolated SQLite DB (never touches repo db.sqlite3 or PostgreSQL)
      - Isolated MEDIA_ROOT and PRIVATE_MEDIA_ROOT
      - Isolated LocMemCache and LocMem EmailBackend (zero external side effects)
      - Non-superuser store manager account (qa_merchant_owner / QaMerchant12345!)
      - Re-run safe: never publishes an unrelated Draft
#>

[CmdletBinding()]
param(
    [int]$Port = 8099,
    [string]$PythonExe = "",
    [switch]$Reset
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot        = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$QaRoot          = Join-Path $env:TEMP "rastisi-live-hero-qa"
$DbPath          = Join-Path $QaRoot "qa_isolated.sqlite3"
$MediaDir        = Join-Path $QaRoot "media"
$PrivateMediaDir = Join-Path $QaRoot "private_media"
$CfgDir          = Join-Path $QaRoot "cfg"

if ($Reset -and (Test-Path $QaRoot)) {
    Write-Host "[QA] Resetting isolated QA directory: $QaRoot" -ForegroundColor Yellow
    Remove-Item -Recurse -Force $QaRoot
}

New-Item -ItemType Directory -Force -Path $QaRoot, $MediaDir, $PrivateMediaDir, $CfgDir | Out-Null

if (-not $PythonExe) {
    $Candidates = @(
        (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
        (Join-Path $RepoRoot "venv\Scripts\python.exe")
    )
    foreach ($c in $Candidates) {
        if (Test-Path $c) { $PythonExe = $c; break }
    }
    if (-not $PythonExe) {
        $cmd = Get-Command python -ErrorAction SilentlyContinue
        if ($cmd) { $PythonExe = $cmd.Source }
    }
}
if (-not $PythonExe) {
    throw "Python 3 executable not found. Pass -PythonExe 'C:\path\to\python.exe'."
}

$SettingsFile      = Join-Path $CfgDir "qa_isolated_settings.py"
$DbPathPy          = $DbPath.Replace("\", "\\")
$MediaDirPy        = $MediaDir.Replace("\", "\\")
$PrivateMediaDirPy = $PrivateMediaDir.Replace("\", "\\")
$SettingsPy        = @"
from shop_core.settings import *  # noqa: F401, F403

DEBUG = True
RASTISI_PLATFORM_PRIMARY_HOST = "rastisi.localhost"
ALLOWED_HOSTS = ["localhost", "127.0.0.1", ".localhost", ".rastisi.localhost"]
CSRF_TRUSTED_ORIGINS = [
    "http://arflex-qa.rastisi.localhost:$Port",
    "http://rastisi.localhost:$Port",
    "http://127.0.0.1:$Port",
]
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": r"$DbPathPy",
    }
}
MEDIA_ROOT = r"$MediaDirPy"
PRIVATE_MEDIA_ROOT = r"$PrivateMediaDirPy"
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "rastisi-owner-qa-isolated",
    },
    RASTISI_RATE_LIMIT_CACHE_ALIAS: {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "rastisi-owner-qa-rate-limit",
    },
}
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
"@
Set-Content -Path $SettingsFile -Value $SettingsPy -Encoding UTF8

Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
$env:RASTISI_OWNER_QA_ISOLATED = "1"
$env:DJANGO_SETTINGS_MODULE    = "qa_isolated_settings"
$env:DJANGO_MEDIA_ROOT         = $MediaDir
$env:DJANGO_PRIVATE_MEDIA_ROOT = $PrivateMediaDir
$env:DJANGO_DEBUG              = "1"
$env:RASTISI_QA_PORT           = "$Port"
if ($env:PYTHONPATH) {
    $env:PYTHONPATH = "$CfgDir;$RepoRoot;$($env:PYTHONPATH)"
} else {
    $env:PYTHONPATH = "$CfgDir;$RepoRoot"
}

Push-Location $RepoRoot
try {
    Write-Host "[1/3] Running Django migrations on isolated SQLite DB..." -ForegroundColor Green
    & $PythonExe manage.py migrate --noinput
    if ($LASTEXITCODE -ne 0) { throw "migrate failed with exit code $LASTEXITCODE" }

    Write-Host "[2/3] Seeding Arflex Owner QA demo store (non-superuser owner)..." -ForegroundColor Green
    $SeedJson = & $PythonExe scripts\seed_owner_qa_live_hero.py
    if ($LASTEXITCODE -ne 0) { throw "seed_owner_qa_live_hero.py failed with exit code $LASTEXITCODE" }
    $SeedInfo = $SeedJson | ConvertFrom-Json

    Write-Host "`n==================================================================" -ForegroundColor Magenta
    Write-Host "  RastiSi Owner QA Ready (RS-HERO-001 & RS-HERO-002)" -ForegroundColor Magenta
    Write-Host "==================================================================" -ForegroundColor Magenta
    Write-Host "  Storefront Home   : $($SeedInfo.storefront_url)"
    Write-Host "  Arflex Brand Page : $($SeedInfo.arflex_brand_url)"
    Write-Host "  Admin Login       : $($SeedInfo.admin_login_url)"
    Write-Host "  Hero Slides Admin : $($SeedInfo.hero_slides_admin_url)"
    Write-Host "  Design Studio     : $($SeedInfo.studio_url)"
    Write-Host "  Merchant Account  : $($SeedInfo.username) / $($SeedInfo.password) (is_superuser=False, role=owner)"
    Write-Host "==================================================================`n" -ForegroundColor Magenta

    Write-Host "[3/3] Starting isolated local Django server on 127.0.0.1:$Port (Ctrl+C to stop)..." -ForegroundColor Green
    & $PythonExe manage.py runserver "127.0.0.1:$Port" --noreload
}
finally {
    Pop-Location
}
