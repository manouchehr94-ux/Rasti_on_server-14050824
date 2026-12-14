<#
.SYNOPSIS
    Safe, completely isolated Windows Owner Acceptance Preview launcher for RastiSi Operations Center.
.DESCRIPTION
    - Pure ASCII (100% Windows PowerShell 5.1 and PowerShell 7+ safe).
    - Never modifies the owner's current Git branch, working tree, local branches, or existing dev/prod DB.
    - Preserves existing preview SQLite database, owner bug reports (e.g. BUG-0003), and audit history across updates.
    - Validates `import django` on candidate virtual environments before running migrations; never picks
      a global Python without Django and never reinstalls dependencies.
    - Runs standard Django runserver with --noreload and prints the exact Chrome URL to open manually
      (never auto-launches a browser).
#>

[CmdletBinding()]
param(
    [string]$RepoPath = "",
    [string]$BundlePath = "",
    [string]$ExpectedBase = "",
    [string]$ExpectedHead = "",
    [string]$Ref = "",
    [string]$VenvPython = "",
    [string]$PreviewRoot = "",
    [int]$Port = 8000,
    [string]$Username = "ops_owner",
    [string]$PreviewPass = ""
)

Set-StrictMode -Version Latest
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

function Invoke-SafeGit {
    param(
        [string]$WorkDir,
        [string[]]$GitArgs
    )
    $allArgs = @("-c", "maintenance.auto=false", "-c", "gc.auto=0", "-C", $WorkDir) + $GitArgs
    $out = & git @allArgs
    if ($LASTEXITCODE -ne 0) {
        throw "git $($GitArgs -join ' ') failed with exit code $LASTEXITCODE"
    }
    return $out
}

function Test-PythonHasDjango {
    param([string]$PythonPath)
    if ([string]::IsNullOrWhiteSpace($PythonPath) -or -not (Test-Path $PythonPath)) {
        return $false
    }
    try {
        & $PythonPath -c "import django" 2>$null | Out-Null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

function Resolve-ExistingVenvPython {
    param([string]$SearchRoot, [string]$Explicit)

    if (-not [string]::IsNullOrWhiteSpace($Explicit)) {
        if (-not (Test-Path $Explicit)) {
            throw "Specified -VenvPython not found: $Explicit"
        }
        $resolvedExplicit = (Resolve-Path $Explicit).Path
        if (-not (Test-PythonHasDjango -PythonPath $resolvedExplicit)) {
            throw "Specified -VenvPython does not have Django installed (import django failed): $resolvedExplicit"
        }
        return $resolvedExplicit
    }

    $candidates = New-Object System.Collections.Generic.List[string]
    if (-not [string]::IsNullOrWhiteSpace($env:VIRTUAL_ENV)) {
        $candidates.Add((Join-Path $env:VIRTUAL_ENV "Scripts\python.exe"))
    }
    $candidates.Add((Join-Path $SearchRoot ".venv\Scripts\python.exe"))
    $candidates.Add((Join-Path $SearchRoot "venv\Scripts\python.exe"))

    if (-not [string]::IsNullOrWhiteSpace($env:USERPROFILE)) {
        $downloadsDir = Join-Path $env:USERPROFILE "Downloads"
        $candidates.Add((Join-Path $downloadsDir "rastisi-a01-preview\.venv\Scripts\python.exe"))
        if (Test-Path $downloadsDir) {
            Get-ChildItem -Path $downloadsDir -Directory -Filter "rastisi*" -ErrorAction SilentlyContinue | ForEach-Object {
                $candidates.Add((Join-Path $_.FullName ".venv\Scripts\python.exe"))
            }
        }
    }

    $checked = New-Object System.Collections.Generic.List[string]
    foreach ($cand in $candidates) {
        if ([string]::IsNullOrWhiteSpace($cand) -or $checked.Contains($cand)) {
            continue
        }
        $checked.Add($cand)
        if (Test-Path $cand) {
            $resolved = (Resolve-Path $cand).Path
            if (Test-PythonHasDjango -PythonPath $resolved) {
                return $resolved
            }
        }
    }

    throw ("No existing Python virtual environment with Django installed was found. " +
           "Checked: $($checked -join '; '). " +
           "Pass -VenvPython <path-to-.venv\Scripts\python.exe> (for example: " +
           "$env:USERPROFILE\Downloads\rastisi-a01-preview\.venv\Scripts\python.exe). " +
           "Global Python without Django is intentionally refused.")
}

$PythonExe = Resolve-ExistingVenvPython -SearchRoot $RepoPath -Explicit $VenvPython
Write-Host "Using validated Django virtualenv Python: $PythonExe" -ForegroundColor Cyan

# Determine target commit and materialize a separate detached worktree (never touching owner's checkout/branches)
$TargetSha = ""
if (-not [string]::IsNullOrWhiteSpace($BundlePath)) {
    if (-not (Test-Path $BundlePath)) { throw "Bundle file not found: $BundlePath" }
    Write-Host "Verifying incremental bundle without modifying any local branch..." -ForegroundColor Cyan
    $verifyOut = Invoke-SafeGit -WorkDir $RepoPath -GitArgs @("bundle", "verify", $BundlePath)
    if (-not [string]::IsNullOrWhiteSpace($ExpectedBase)) {
        if (($verifyOut -join "`n") -notmatch [regex]::Escape($ExpectedBase)) {
            throw "Bundle prerequisite mismatch: expected base $ExpectedBase"
        }
    }

    $RefLine = (Invoke-SafeGit -WorkDir $RepoPath -GitArgs @("bundle", "list-heads", $BundlePath) | Select-Object -First 1)
    if ([string]::IsNullOrWhiteSpace($RefLine)) {
        throw "Could not read ref from bundle $BundlePath"
    }
    $TargetSha = ($RefLine -split "\s+")[0].Trim()
    if (-not [string]::IsNullOrWhiteSpace($ExpectedHead) -and $TargetSha -ne $ExpectedHead) {
        throw "Bundle HEAD mismatch: expected $ExpectedHead, got $TargetSha"
    }
    if (-not [string]::IsNullOrWhiteSpace($Ref) -and $TargetSha -ne $Ref) {
        throw "Bundle HEAD ($TargetSha) does not match requested -Ref ($Ref)"
    }

    # Fetch ONLY into FETCH_HEAD (never writes/creates/updates any local branch)
    Invoke-SafeGit -WorkDir $RepoPath -GitArgs @("fetch", "--no-tags", $BundlePath, "HEAD") | Out-Null
} elseif (-not [string]::IsNullOrWhiteSpace($Ref)) {
    $TargetSha = (Invoke-SafeGit -WorkDir $RepoPath -GitArgs @("rev-parse", "--verify", "$Ref^{commit}") | Select-Object -First 1).Trim()
    if (-not [string]::IsNullOrWhiteSpace($ExpectedHead) -and $TargetSha -ne $ExpectedHead) {
        throw "Resolved -Ref ($TargetSha) does not match -ExpectedHead ($ExpectedHead)"
    }
} else {
    $TargetSha = (Invoke-SafeGit -WorkDir $RepoPath -GitArgs @("rev-parse", "--verify", "HEAD^{commit}") | Select-Object -First 1).Trim()
}

$WorktreeDir = Join-Path $BaseAppDir "worktree"
New-Item -ItemType Directory -Force -Path $BaseAppDir | Out-Null
if (Test-Path $WorktreeDir) {
    Write-Host "Updating detached preview worktree to $TargetSha..." -ForegroundColor Cyan
    Invoke-SafeGit -WorkDir $WorktreeDir -GitArgs @("checkout", "--detach", $TargetSha) | Out-Null
} else {
    Write-Host "Creating separate detached preview worktree at $WorktreeDir..." -ForegroundColor Cyan
    Invoke-SafeGit -WorkDir $RepoPath -GitArgs @("worktree", "add", "--detach", $WorktreeDir, $TargetSha) | Out-Null
}
$AppWorkDir = (Resolve-Path $WorktreeDir).Path

# Prepare marked isolated preview runtime directory (strictly non-destructive; preserves existing db.sqlite3 and BUG-0003)
New-Item -ItemType Directory -Force -Path $PreviewRoot | Out-Null
$ResolvedPreviewRoot = (Resolve-Path $PreviewRoot).Path
$MarkerFile = Join-Path $ResolvedPreviewRoot ".rastisi-ops-preview-root"
if (-not (Test-Path $MarkerFile)) {
    Set-Content -Path $MarkerFile -Value "rastisi-ops-preview-isolated-root" -Encoding ASCII
}

# Clear ALL production / external service environment variables before booting settings_ops_preview
$VarsToClear = @(
    "DATABASE_URL", "PGHOST", "PGPORT", "PGDATABASE", "PGUSER", "PGPASSWORD",
    "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD", "DJANGO_DB_ENGINE", "DJANGO_DB_NAME",
    "REDIS_URL", "RASTISI_RATE_LIMIT_CACHE_URL",
    "DJANGO_MEDIA_ROOT", "DJANGO_PRIVATE_MEDIA_ROOT", "DJANGO_STATIC_ROOT",
    "RASTISI_BACKUP_STATE_DIR", "RASTISI_RELEASE_STATE_DIR",
    "RASTISI_OWNER_SMS_API_KEY", "RASTISI_OWNER_SMS_PASSWORD", "RASTISI_OWNER_SMS_USERNAME",
    "DJANGO_EMAIL_HOST", "DJANGO_EMAIL_HOST_USER", "DJANGO_EMAIL_HOST_PASSWORD",
    "PAYMENT_CREDENTIAL_KEY", "RASTISI_EMAIL_DNS_RFC2136_KEY_SECRET"
)
foreach ($varName in $VarsToClear) {
    Remove-Item "Env:$varName" -ErrorAction SilentlyContinue
}

$env:DJANGO_SETTINGS_MODULE = "shop_core.settings_ops_preview"
$env:RASTISI_OPS_MODE = "local_preview"
$env:RASTISI_OPS_PREVIEW_ROOT = $ResolvedPreviewRoot
$env:RASTISI_PREVIEW_OWNER_PASSWORD = $PreviewPass

Set-Location $AppWorkDir

Write-Host "Running additive migrations on isolated preview SQLite database (preserving existing data)..." -ForegroundColor Cyan
& $PythonExe manage.py migrate --noinput
if ($LASTEXITCODE -ne 0) { throw "Django migrate failed with exit code $LASTEXITCODE" }

Write-Host "Ensuring idempotent local preview fixtures (existing bug reports and audit logs are preserved)..." -ForegroundColor Cyan
& $PythonExe manage.py seed_ops_preview --username $Username --password $PreviewPass
if ($LASTEXITCODE -ne 0) { throw "seed_ops_preview failed with exit code $LASTEXITCODE" }

$LoginUrl = "http://platformadmins.rastisi.localhost:$Port/login/"
$OpsUrl = "http://platformadmins.rastisi.localhost:$Port/ops/"

Write-Host ""
Write-Host "========================================================================" -ForegroundColor Green
Write-Host " RastiSi Operations Center - ISOLATED LOCAL PREVIEW (SIMULATED DATA)" -ForegroundColor Green
Write-Host "========================================================================" -ForegroundColor Green
Write-Host " Open manually in Chrome : $LoginUrl" -ForegroundColor Yellow
Write-Host " Direct Ops Center URL   : $OpsUrl" -ForegroundColor Yellow
Write-Host " Login Email             : owner@rastisi.localhost" -ForegroundColor White
Write-Host " Preview Username        : $Username" -ForegroundColor White
Write-Host " Preview Credential      : $PreviewPass" -ForegroundColor White
Write-Host " Detached Worktree       : $AppWorkDir ($TargetSha)" -ForegroundColor Gray
Write-Host " Isolated Runtime Root   : $ResolvedPreviewRoot" -ForegroundColor Gray
Write-Host " Dedicated SQLite DB     : $(Join-Path $ResolvedPreviewRoot 'db.sqlite3') (PRESERVED)" -ForegroundColor Gray
Write-Host " Production / Dev DB     : UNTOUCHED (settings_ops_preview)" -ForegroundColor Green
Write-Host "========================================================================" -ForegroundColor Green
Write-Host "Browser is NOT auto-launched. Copy and open the Chrome URL above manually." -ForegroundColor Cyan
Write-Host ""

& $PythonExe manage.py runserver "127.0.0.1:$Port" --noreload
if ($LASTEXITCODE -ne 0) { throw "Django runserver exited with code $LASTEXITCODE" }
