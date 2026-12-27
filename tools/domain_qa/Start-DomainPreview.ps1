<#
.SYNOPSIS
  Isolated local VISUAL preview of the RastiSi custom-domain wizard and operations center (Windows PowerShell 5.1 or 7).

.DESCRIPTION
  What it does, in order:
    1. Refuses to run if it would touch your existing working tree or a database other than its own.
    2. Clones the candidate branch into its OWN folder (default: %LOCALAPPDATA%\RastiSiDomainPreview\src). Your existing working tree is
       never modified, checked out or fetched into.
    3. Reuses a compatible Python virtual environment when one is found (the one already active, then <ExistingRepo>\.venv); it only READS
       it. If none is compatible it creates its own venv inside the preview folder and installs requirements there.
    4. Uses ONE explicit SQLite file inside the preview folder (RASTISI_SQLITE_PATH) and removes DATABASE_URL from this process, so no
       production or other database can be reached.
    5. Runs migrations, then `manage.py prepare_domain_preview` (synthetic owner, specialist, store, plan check, demo domain).
    6. Starts the standard Django development server with --noreload, with FAKE DNS and FAKE HTTPS that you control from a second window
       with Set-FakeInternet.ps1.

  It installs no browser, no Playwright, no Chromium. It sends no SMS, makes no DNS lookup and no TLS connection. This is a VISUAL preview of
  the screens and the flow: it is NOT a test of Nginx, certificates, the edge agent, real DNS or any real provider.

.PARAMETER ExistingRepo
  Optional. Your existing working tree. Used only to find a compatible virtual environment (read-only). Never modified.
.PARAMETER ExpectedSha
  Strongly recommended: the commit printed in the PR description. The script checks that exact commit out (detached) and stops if it differs.
.PARAMETER Reset
  Deletes ONLY the preview database file and rebuilds the fixtures.
.PARAMETER NoStart
  Prepare everything but do not start the server.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\Start-DomainPreview.ps1 -ExpectedSha <sha-from-the-PR>
#>
[CmdletBinding()]
param(
    [string]$ExistingRepo = "",
    [string]$PreviewRoot = (Join-Path $env:LOCALAPPDATA "RastiSiDomainPreview"),
    [string]$RepoUrl = "https://github.com/manouchehr94-ux/Rasti_on_server-14050824.git",
    [string]$Branch = "kiro/custom-domain-management-center",
    [string]$ExpectedSha = "",
    [int]$Port = 8000,
    [switch]$Reset,
    [switch]$NoStart
)

$ErrorActionPreference = "Stop"

function Write-Step([string]$Text) { Write-Host ""; Write-Host "== $Text" -ForegroundColor Cyan }

function Invoke-Native {
    param([string]$File, [string[]]$Arguments)
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"      # a native tool writing to stderr must not abort the script
    try {
        & $File @Arguments 2>&1 | Out-Host
        return $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $previous
    }
}

function Test-PythonEnv([string]$PythonExe) {
    if (-not $PythonExe -or -not (Test-Path -LiteralPath $PythonExe)) { return $false }
    # Every third-party package the project imports with SQLite and DEBUG on. An environment missing any of them is NOT reused (a half-matching
    # environment from an older checkout would otherwise fail later with a traceback); the launcher builds its own instead.
    $probe = "import sys, django, dns.resolver, PIL, jdatetime, requests, cryptography, bs4, openpyxl, socks, altcha, altcha_django; v = django.VERSION; sys.exit(0 if (sys.version_info[:2] >= (3, 12) and v[0] == 5 and v[1] >= 2) else 1)"
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $PythonExe -c $probe 2>&1 | Out-Null
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $previous
    }
}

# --- 1. safety -----------------------------------------------------------------------------------------------------------------
Write-Step "Safety checks"
$PreviewRoot = [System.IO.Path]::GetFullPath($PreviewRoot)
if ($ExistingRepo) {
    $ExistingRepo = [System.IO.Path]::GetFullPath($ExistingRepo)
    if (($PreviewRoot.TrimEnd("\") + "\").StartsWith($ExistingRepo.TrimEnd("\") + "\", [System.StringComparison]::OrdinalIgnoreCase) -or
        ($ExistingRepo.TrimEnd("\") + "\").StartsWith($PreviewRoot.TrimEnd("\") + "\", [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "The preview folder and your existing working tree must be different, separate folders. PreviewRoot=$PreviewRoot ExistingRepo=$ExistingRepo"
    }
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "git was not found on PATH." }
New-Item -ItemType Directory -Force -Path $PreviewRoot | Out-Null
$dataDir = Join-Path $PreviewRoot "data"
New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
$srcDir = Join-Path $PreviewRoot "src"
$dbPath = Join-Path $dataDir "preview.sqlite3"
$statePath = Join-Path $dataDir "fake_infra_state.json"
Write-Host "Preview folder : $PreviewRoot"
Write-Host "Preview source : $srcDir (a separate clone; your working tree is not touched)"
Write-Host "Preview database: $dbPath"
Write-Host "Fake-DNS state  : $statePath"

# --- 2. source -----------------------------------------------------------------------------------------------------------------
Write-Step "Source"
if (-not (Test-Path -LiteralPath (Join-Path $srcDir ".git"))) {
    if ((Test-Path -LiteralPath $srcDir) -and (Get-ChildItem -LiteralPath $srcDir -Force | Select-Object -First 1)) {
        throw "$srcDir exists and is not a git clone made by this script. Choose another -PreviewRoot or remove that folder yourself."
    }
    $code = Invoke-Native "git" @("clone", "--branch", $Branch, "--single-branch", $RepoUrl, $srcDir)
    if ($code -ne 0) { throw "git clone failed (exit $code)." }
} else {
    $code = Invoke-Native "git" @("-C", $srcDir, "fetch", "origin", $Branch)
    if ($code -ne 0) { throw "git fetch failed (exit $code)." }
}
if ($ExpectedSha) {
    $code = Invoke-Native "git" @("-C", $srcDir, "checkout", "--detach", $ExpectedSha)
    if ($code -ne 0) { throw "Could not check out $ExpectedSha." }
} else {
    $code = Invoke-Native "git" @("-C", $srcDir, "checkout", "--detach", "origin/$Branch")
    if ($code -ne 0) { throw "Could not check out origin/$Branch." }
    Write-Warning "No -ExpectedSha given: previewing the current tip of $Branch. Pass the SHA from the PR description to be exact."
}
$head = (& git -C $srcDir rev-parse HEAD).Trim()
if ($ExpectedSha -and -not $head.StartsWith($ExpectedSha.ToLowerInvariant())) { throw "HEAD is $head, expected $ExpectedSha." }
Write-Host "Previewing commit $head"

# --- 3. python -----------------------------------------------------------------------------------------------------------------
Write-Step "Python environment"
$python = $null
$candidates = @()
if ($env:VIRTUAL_ENV) { $candidates += (Join-Path $env:VIRTUAL_ENV "Scripts\python.exe") }
if ($ExistingRepo) { $candidates += (Join-Path $ExistingRepo ".venv\Scripts\python.exe") }
$candidates += (Join-Path $PreviewRoot "venv\Scripts\python.exe")
foreach ($candidate in $candidates) {
    if (Test-PythonEnv $candidate) { $python = $candidate; Write-Host "Reusing the compatible environment: $candidate (read only)"; break }
}
if (-not $python) {
    $venv = Join-Path $PreviewRoot "venv"
    Write-Host "No compatible environment found; creating one inside the preview folder: $venv"
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) { $code = Invoke-Native "py" @("-3.12", "-m", "venv", $venv) } else { $code = Invoke-Native "python" @("-m", "venv", $venv) }
    if ($code -ne 0) { throw "Could not create a virtual environment (Python 3.12 is required)." }
    $python = Join-Path $venv "Scripts\python.exe"
    $code = Invoke-Native $python @("-m", "pip", "install", "--upgrade", "pip")
    $code = Invoke-Native $python @("-m", "pip", "install", "-r", (Join-Path $srcDir "requirements.txt"))
    if ($code -ne 0) { throw "pip install failed (exit $code)." }
    if (-not (Test-PythonEnv $python)) { throw "The new environment is not usable (needs Python 3.12 and Django 5.2)." }
}
Set-Content -LiteralPath (Join-Path $PreviewRoot "python-path.txt") -Value $python -Encoding UTF8
Set-Content -LiteralPath (Join-Path $PreviewRoot "src-path.txt") -Value $srcDir -Encoding UTF8
Set-Content -LiteralPath (Join-Path $PreviewRoot "fake-infra-state-path.txt") -Value $statePath -Encoding UTF8

# --- 4. environment (this process only) --------------------------------------------------------------------------------------------
Write-Step "Isolated settings (this window only)"
if ($Reset -and (Test-Path -LiteralPath $dbPath)) { Remove-Item -LiteralPath $dbPath -Force; Write-Host "Removed the preview database." }
# Nothing the owner's shell exports may leak into the preview: every RASTISI_*, DJANGO_*, DATABASE_*, PAYMENT_* and database/cache variable is
# removed from THIS process (the shell itself is not changed) before the preview's own values are set below.
$inherited = @(Get-ChildItem Env: | Where-Object { $_.Name -match '^(RASTISI_|DJANGO_|DATABASE_|PAYMENT_|PG[A-Z]+$|REDIS|SENTRY|SMS_|ZIBAL|ZARINPAL)' } | ForEach-Object { $_.Name })
foreach ($name in $inherited) {
    Remove-Item -LiteralPath ("Env:" + $name) -ErrorAction SilentlyContinue
}
if ($inherited.Count -gt 0) { Write-Host ("Ignored {0} inherited setting(s) of this shell: {1}" -f $inherited.Count, ($inherited -join ", ")) }
$env:DJANGO_DEBUG = "True"
$env:RASTISI_SQLITE_PATH = $dbPath
$env:RASTISI_FAKE_INFRA_STATE = $statePath
$env:RASTISI_DNS_VERIFICATION_MODE = "simulated"   # explicit: every DNS, routing and HTTPS answer is a labelled simulation; nothing queries real DNS
$env:RASTISI_DEV_OTP_CODE = "123456"
$env:RASTISI_DEFAULT_PLAN_CODE = "none"       # no automatic subscription: the plan can never block the demonstration
$env:PYTHONUTF8 = "1"
Set-Location -LiteralPath $srcDir

# the port must be free BEFORE anything is prepared, so a busy port is a clear message rather than a late server error
if (-not $NoStart) {
    try {
        $probeListener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $Port)
        $probeListener.Start()
        $probeListener.Stop()
    } catch {
        throw "Port $Port is already in use on 127.0.0.1. Close what uses it or choose another with -Port."
    }
}

# --- 5. database and fixtures --------------------------------------------------------------------------------------------------
Write-Step "Verify resolved Django settings before migrating"
$settingsCheck = 'import os, pathlib, sys, django; os.environ.setdefault("DJANGO_SETTINGS_MODULE", "shop_core.settings"); django.setup(); from django.conf import settings; from apps.stores.services import dns_verification_mode; db = settings.DATABASES["default"]; engine = db.get("ENGINE", ""); expected = pathlib.Path(sys.argv[1]).resolve(); actual = pathlib.Path(str(db.get("NAME", ""))).resolve(); ok = bool(settings.DEBUG and "sqlite" in engine and actual == expected and dns_verification_mode.is_simulated()); print("Resolved settings: DEBUG=%s ENGINE=%s DB=%s DNS_MODE=%s" % (settings.DEBUG, engine, actual, settings.RASTISI_DNS_VERIFICATION_MODE)); sys.exit(0 if ok else 1)'
$code = Invoke-Native $python @("-c", $settingsCheck, $dbPath)
if ($code -ne 0) { throw "Resolved Django settings check failed (requires DEBUG=True, exact isolated SQLite DB, and simulated DNS mode). Refusing to migrate." }

Write-Step "Database and synthetic fixtures"
$code = Invoke-Native $python @("manage.py", "migrate", "--noinput")
if ($code -ne 0) { throw "migrate failed (exit $code)." }
$code = Invoke-Native $python @("manage.py", "prepare_domain_preview")
if ($code -ne 0) { throw "prepare_domain_preview failed (exit $code). Nothing else was done." }

Write-Host ""
Write-Host "Controls for the fake internet (open a SECOND PowerShell window):" -ForegroundColor Yellow
Write-Host "  powershell -ExecutionPolicy Bypass -File `"$srcDir\tools\domain_qa\Set-FakeInternet.ps1`" -PreviewRoot `"$PreviewRoot`" -Action status|txt-missing|txt-on|txt-wrong|txt-pending|txt-unavailable|routing-on|tls-on|all-on|reset"
Write-Host "Every result is a SIMULATION and says so on the screen; the active TXT scenario is named on the domain page." -ForegroundColor Yellow
Write-Host "Open the pages above in Chrome, Edge or Firefox (names ending in .localhost resolve to this computer)."
Write-Host "This is a VISUAL preview with FAKE DNS and HTTPS: it does not test Nginx, certificates, the agent, real DNS or any provider." -ForegroundColor Yellow

if ($NoStart) { Write-Host "Prepared; not started (-NoStart)."; return }

# --- 6. server ------------------------------------------------------------------------------------------------------------------
Write-Step "Starting the development server (Ctrl+C stops it)"
& $python (Join-Path $srcDir "tools\domain_qa\fake_infra_server.py") runserver "127.0.0.1:$Port"
