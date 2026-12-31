<#
.SYNOPSIS
    RastiSi Unified Local Owner QA Launcher (RS-HERO + Universal Responsive Media)
    Q4-03 / Q4-04 — Fail-Closed, Fully Isolated, PowerShell 5.1 Compatible.

.DESCRIPTION
    Starts a strictly isolated local Django instance on port 8023 (configurable) under a dedicated temp directory:
      - Mandatory, fail-closed Git identity verification: stops if Git is missing, HEAD/TREE mismatches,
        or Working Tree is dirty.
      - Checks Python & Django dependencies BEFORE any -Reset operation.
      - Reparse-point / symlink / junction guard on temp root, QA directory, DB, WAL/SHM/journal, media dirs.
      - Ownership marker guard (.rastisi_owner_qa_marker) written as UTF-8 WITHOUT BOM (reads BOM & non-BOM safely).
      - Safe controlled -Reset switch (only deletes verified marker-owned QA root).
      - Safe port 8023 management: checks availability without killing unrelated processes.
      - Strict isolation: SQLite DB, MEDIA_ROOT, PRIVATE_MEDIA_ROOT, LocMemCache, LocMem EmailBackend,
        scrubs DATABASE_URL/REDIS_URL/CACHE_URL/EMAIL_URL, restores ALL env vars in finally.
      - Real two-process Windows file lock + SQLite EXCLUSIVE migration lock contention proof (WINDOWS_MULTIPROC_LOCK_PASS).
      - Deterministic, idempotent non-superuser seed with >= 2 independent Hero sliders & marked PNGs.
#>

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedHead,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$ExpectedTree,

    [int]$Port = 8023,
    [string]$PythonExe = "",
    [string]$ExpectedBranch = "",
    [switch]$Reset,
    [switch]$BackupExisting,
    [switch]$SeedMissingSamples,
    [switch]$RunBrowserTests
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
if ($BackupExisting -and $Reset) { throw "BackupExisting cannot be combined with Reset." }

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Write-Utf8NoBomFile {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string]$Content
    )
    [System.IO.File]::WriteAllText($FilePath, $Content, $Utf8NoBom)
}

function Read-NormalizedUtf8Text {
    param([Parameter(Mandatory = $true)][string]$FilePath)
    $rawText = [System.IO.File]::ReadAllText($FilePath, [System.Text.Encoding]::UTF8)
    if ($rawText.Length -gt 0 -and [int][char]$rawText[0] -eq 0xFEFF) {
        $rawText = $rawText.Substring(1)
    }
    return $rawText.TrimEnd([char[]]@([char]13, [char]10))
}

function Assert-NotReparsePoint {
    param([Parameter(Mandatory = $true)][string]$PathToCheck)
    $trimChars = [char[]]@([char]92, [char]47)
    $cursor = [System.IO.Path]::GetFullPath($PathToCheck).TrimEnd($trimChars)
    $root = [System.IO.Path]::GetPathRoot($cursor).TrimEnd($trimChars)
    while ($cursor -and $cursor.Length -gt $root.Length) {
        if (Test-Path -LiteralPath $cursor) {
            $item = Get-Item -LiteralPath $cursor -Force
            if (($item.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "FAIL-CLOSED: مسیر یا والد '$cursor' یک Symlink یا Junction است؛ عملیات برای حفظ ایمنی متوقف شد."
            }
        }
        $parent = [System.IO.Path]::GetDirectoryName($cursor)
        if (-not $parent -or $parent -eq $cursor) { break }
        $cursor = $parent.TrimEnd($trimChars)
    }
}

function Assert-SafeCanonicalChildPath {
    param(
        [Parameter(Mandatory = $true)][string]$RootDir,
        [Parameter(Mandatory = $true)][string]$ChildPath
    )
    $trimChars = [char[]]@([char]92, [char]47)
    $fullRoot = [System.IO.Path]::GetFullPath($RootDir).TrimEnd($trimChars)
    $fullChild = [System.IO.Path]::GetFullPath($ChildPath).TrimEnd($trimChars)
    $sep = [System.IO.Path]::DirectorySeparatorChar
    if ($fullChild -ne $fullRoot -and -not $fullChild.StartsWith(($fullRoot + $sep), [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "FAIL-CLOSED: خروج مسیر از ریشهٔ ایزوله QA شناسایی شد؛ '$ChildPath' خارج از '$RootDir' است."
    }
    Assert-NotReparsePoint -PathToCheck $fullChild
}

function Assert-NoReparsePointsInTree {
    param([Parameter(Mandatory = $true)][string]$RootDir)
    Assert-NotReparsePoint -PathToCheck $RootDir
    if (Test-Path -LiteralPath $RootDir) {
        $queue = New-Object System.Collections.Generic.Queue[string]
        $queue.Enqueue($RootDir)
        while ($queue.Count -gt 0) {
            $cur = $queue.Dequeue()
            Assert-SafeCanonicalChildPath -RootDir $RootDir -ChildPath $cur
            $curItem = Get-Item -LiteralPath $cur -Force
            if ($curItem.PSIsContainer) {
                foreach ($entry in (Get-ChildItem -LiteralPath $cur -Force -ErrorAction Stop)) {
                    Assert-SafeCanonicalChildPath -RootDir $RootDir -ChildPath $entry.FullName
                    if ($entry.PSIsContainer) {
                        $queue.Enqueue($entry.FullName)
                    }
                }
            }
        }
    }
}

$RepoRoot        = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$QaRoot          = Join-Path $env:TEMP ("rastisi-unified-qa-" + $Port)
$MarkerFile      = Join-Path $QaRoot ".rastisi_owner_qa_marker"
$MarkerToken     = "RASTISI_UNIFIED_OWNER_QA_ISOLATED_ROOT=1"
$DbPath          = Join-Path $QaRoot "qa_isolated.sqlite3"
$MediaDir        = Join-Path $QaRoot "media"
$PrivateMediaDir = Join-Path $QaRoot "private_media"
$CfgDir          = Join-Path $QaRoot "cfg"

# Snapshot environment variables to restore cleanly in finally
$TrackedEnvVars = @(
    "DATABASE_URL", "REDIS_URL", "CACHE_URL", "EMAIL_URL",
    "RASTISI_R4_COMPOSITION_ENABLED", "RASTISI_OWNER_QA_ISOLATED",
    "DJANGO_SETTINGS_MODULE", "DJANGO_MEDIA_ROOT", "DJANGO_PRIVATE_MEDIA_ROOT",
    "DJANGO_DEBUG", "RASTISI_QA_PORT", "RASTISI_QA_DB_PATH",
    "SFB_BROWSER_TESTS", "PYTHONPATH", "PYTHONUTF8"
)
$SavedEnv = @{}
foreach ($k in $TrackedEnvVars) {
    $item = Get-Item -Path ("Env:" + $k) -ErrorAction SilentlyContinue
    if ($null -ne $item) {
        $SavedEnv[$k] = $item.Value
    } else {
        $SavedEnv[$k] = $null
    }
}

Push-Location -LiteralPath $RepoRoot
try {
    # 1. Fail-closed Git identity & clean Working Tree preflight (NEVER bypass if Git is absent)
    $GitCmd = Get-Command git -ErrorAction SilentlyContinue
    if ($null -eq $GitCmd) {
        throw "FAIL-CLOSED: ابزار Git در PATH یافت نشد؛ بررسی هویت HEAD/TREE ممکن نیست."
    }

    $ActualHead = (& git rev-parse HEAD)
    if ($LASTEXITCODE -ne 0) { throw "FAIL-CLOSED: اجرای git rev-parse HEAD ناموفق بود (exit=$LASTEXITCODE)." }
    $ActualHead = ($ActualHead | Out-String).Trim()

    $ActualTree = (& git rev-parse "HEAD^{tree}")
    if ($LASTEXITCODE -ne 0) { throw "FAIL-CLOSED: اجرای git rev-parse HEAD^{tree} ناموفق بود (exit=$LASTEXITCODE)." }
    $ActualTree = ($ActualTree | Out-String).Trim()

    $ActualBranch = (& git rev-parse --abbrev-ref HEAD)
    if ($LASTEXITCODE -ne 0) { throw "FAIL-CLOSED: اجرای git rev-parse --abbrev-ref HEAD ناموفق بود (exit=$LASTEXITCODE)." }
    $ActualBranch = ($ActualBranch | Out-String).Trim()

    $Porcelain = (& git status --porcelain)
    if ($LASTEXITCODE -ne 0) { throw "FAIL-CLOSED: اجرای git status --porcelain ناموفق بود (exit=$LASTEXITCODE)." }

    if ($ActualHead -ne $ExpectedHead) {
        throw "FAIL-CLOSED: عدم تطابق HEAD گیت. مورد انتظار=$ExpectedHead فعلی=$ActualHead"
    }
    if ($ActualTree -ne $ExpectedTree) {
        throw "FAIL-CLOSED: عدم تطابق TREE گیت. مورد انتظار=$ExpectedTree فعلی=$ActualTree"
    }
    if ($ExpectedBranch -and ($ActualBranch -ne $ExpectedBranch)) {
        throw "FAIL-CLOSED: عدم تطابق شاخهٔ گیت. مورد انتظار=$ExpectedBranch فعلی=$ActualBranch"
    }
    if ($Porcelain) {
        throw "FAIL-CLOSED: Working Tree دارای تغییرات ثبت‌نشده است؛ پیش از اجرای Owner QA مخزن را پاکسازی کنید."
    }
    Write-Host "[PREFLIGHT] Verified Git HEAD=$ActualHead TREE=$ActualTree BRANCH=$ActualBranch (clean worktree)" -ForegroundColor Cyan

    # 2. Check target port availability WITHOUT killing unrelated processes
    $PortListener = $null
    try {
        $PortListener = New-Object System.Net.Sockets.TcpListener([System.Net.IPAddress]::Loopback, $Port)
        $PortListener.Start()
    } catch {
        $OwnerInfo = ""
        $ConnCmd = Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue
        if ($null -ne $ConnCmd) {
            $Conns = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
            if ($Conns) {
                $PidList = ($Conns | Select-Object -ExpandProperty OwningProcess -Unique) -join ", "
                $OwnerInfo = " (PID: $PidList)"
            }
        }
        throw "FAIL-CLOSED: پورت $Port در حال استفاده است$OwnerInfo. هیچ سرویس دیگری بسته نشد؛ پورت را آزاد کنید یا -Port دیگری بدهید."
    } finally {
        if ($null -ne $PortListener) {
            $PortListener.Stop()
        }
    }
    Write-Host "[PREFLIGHT] Port $Port is free on 127.0.0.1" -ForegroundColor Cyan

    # 3. Explicit Python & Django dependency verification BEFORE any -Reset operation
    if (-not $PythonExe) {
        $Candidates = @(
            (Join-Path $RepoRoot ".venv\Scripts\python.exe"),
            (Join-Path $RepoRoot "venv\Scripts\python.exe")
        )
        foreach ($c in $Candidates) {
            if (Test-Path -LiteralPath $c) { $PythonExe = $c; break }
        }
        if (-not $PythonExe) {
            $cmd = Get-Command python -ErrorAction SilentlyContinue
            if ($cmd) { $PythonExe = $cmd.Source }
        }
    }
    if (-not $PythonExe -or -not (Test-Path -LiteralPath $PythonExe)) {
        throw "FAIL-CLOSED: مفسر Python 3 یافت نشد. مسیر صحیح را با -PythonExe 'C:\path\to\python.exe' بدهید."
    }
    $DepCheck = & $PythonExe -c "import django, PIL; print(django.get_version())" 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "FAIL-CLOSED: وابستگی‌های Django/Pillow در مفسر '$PythonExe' نصب نیستند؛ پیش از ادامه venv پروژه را فعال یا با -PythonExe مشخص کنید. جزئیات: $DepCheck"
    }
    Write-Host "[PREFLIGHT] Python=$PythonExe (Django $DepCheck)" -ForegroundColor Cyan

    # 4. Prepare isolated QA root with recursive reparse-point, canonical containment & ownership marker protection
    Assert-NotReparsePoint -PathToCheck $env:TEMP
    Assert-SafeCanonicalChildPath -RootDir $env:TEMP -ChildPath $QaRoot
    if (Test-Path -LiteralPath $QaRoot) {
        Assert-NoReparsePointsInTree -RootDir $QaRoot
        if (-not (Test-Path -LiteralPath $MarkerFile)) {
            throw "FAIL-CLOSED: پوشهٔ '$QaRoot' فاقد فایل مالکیت '$MarkerFile' است؛ برای حفاظت از داده‌ها هیچ تغییری انجام نشد."
        }
        Assert-NotReparsePoint -PathToCheck $MarkerFile
        $MarkerContent = Read-NormalizedUtf8Text -FilePath $MarkerFile
        if ($MarkerContent -ne $MarkerToken) {
            throw "FAIL-CLOSED: محتوای فایل مالکیت '$MarkerFile' نامعتبر است؛ عملیات متوقف شد."
        }
        foreach ($sqliteFile in @($DbPath, ($DbPath + "-wal"), ($DbPath + "-shm"), ($DbPath + "-journal"))) {
            Assert-SafeCanonicalChildPath -RootDir $QaRoot -ChildPath $sqliteFile
        }
        if ($BackupExisting) {
            # Snapshot the complete verified QA root, including SQLite sidecars
            # and both media trees, before migration or seed.
            $BackupRoot = Join-Path $env:TEMP ("rastisi-unified-qa-" + $Port + "-backup-" + [Guid]::NewGuid().ToString("N"))
            Assert-SafeCanonicalChildPath -RootDir $env:TEMP -ChildPath $BackupRoot
            if (Test-Path -LiteralPath $BackupRoot) { throw "Backup destination already exists." }
            Copy-Item -LiteralPath $QaRoot -Destination $BackupRoot -Recurse -Force -ErrorAction Stop
            Assert-NoReparsePointsInTree -RootDir $BackupRoot
            foreach ($SourceFile in (Get-ChildItem -LiteralPath $QaRoot -File -Recurse -Force)) {
                $RelativeFile = $SourceFile.FullName.Substring($QaRoot.TrimEnd([char[]]@([char]92, [char]47)).Length + 1)
                $BackupFile = Join-Path $BackupRoot $RelativeFile
                Assert-SafeCanonicalChildPath -RootDir $BackupRoot -ChildPath $BackupFile
                if ((Get-FileHash -LiteralPath $SourceFile.FullName -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $BackupFile -Algorithm SHA256).Hash) {
                    throw "Backup verification failed: $RelativeFile"
                }
            }
            Write-Host "[QA] Verified complete backup: $BackupRoot" -ForegroundColor Cyan
        }
        if ($Reset) {
            Assert-NoReparsePointsInTree -RootDir $QaRoot
            Write-Host "[QA] Controlled reset of verified isolated QA directory: $QaRoot" -ForegroundColor Yellow
            Remove-Item -LiteralPath $QaRoot -Recurse -Force
        }
    }
    New-Item -ItemType Directory -Force -Path $QaRoot, $MediaDir, $PrivateMediaDir, $CfgDir | Out-Null
    foreach ($subPath in @(
        $MarkerFile, $CfgDir, (Join-Path $CfgDir "qa_unified_settings.py"),
        $DbPath, ($DbPath + "-wal"), ($DbPath + "-shm"), ($DbPath + "-journal"),
        $MediaDir, $PrivateMediaDir, (Join-Path $QaRoot "windows_migration_lock_probe.lock")
    )) {
        Assert-SafeCanonicalChildPath -RootDir $QaRoot -ChildPath $subPath
    }
    # Q4-03: Always write marker & settings as UTF-8 WITHOUT BOM (PowerShell 5.1 safe)
    Write-Utf8NoBomFile -FilePath $MarkerFile -Content ($MarkerToken + "`n")

    # 5. Write isolated settings module reading paths from env vars (100% safe for spaces & Persian/Unicode paths)
    $SettingsFile = Join-Path $CfgDir "qa_unified_settings.py"
    $SettingsPy = @"
import os
from shop_core.settings import *  # noqa: F401, F403

DEBUG = True
RASTISI_R4_COMPOSITION_ENABLED = True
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
        "NAME": os.environ["RASTISI_QA_DB_PATH"],
    }
}
MEDIA_ROOT = os.environ["DJANGO_MEDIA_ROOT"]
PRIVATE_MEDIA_ROOT = os.environ["DJANGO_PRIVATE_MEDIA_ROOT"]
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "rastisi-unified-qa-isolated-$Port",
    },
    RASTISI_RATE_LIMIT_CACHE_ALIAS: {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "rastisi-unified-qa-ratelimit-$Port",
    },
}
EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
"@
    Write-Utf8NoBomFile -FilePath $SettingsFile -Content $SettingsPy

    # 6. Scrub external env vars & activate isolated QA env
    Remove-Item Env:DATABASE_URL -ErrorAction SilentlyContinue
    Remove-Item Env:REDIS_URL    -ErrorAction SilentlyContinue
    Remove-Item Env:CACHE_URL    -ErrorAction SilentlyContinue
    Remove-Item Env:EMAIL_URL    -ErrorAction SilentlyContinue

    $env:PYTHONUTF8                     = "1"
    $env:RASTISI_R4_COMPOSITION_ENABLED = "1"
    $env:RASTISI_OWNER_QA_ISOLATED      = "1"
    $env:DJANGO_SETTINGS_MODULE         = "qa_unified_settings"
    $env:RASTISI_QA_DB_PATH             = $DbPath
    $env:DJANGO_MEDIA_ROOT              = $MediaDir
    $env:DJANGO_PRIVATE_MEDIA_ROOT      = $PrivateMediaDir
    $env:DJANGO_DEBUG                   = "1"
    $env:RASTISI_QA_PORT                = "$Port"
    if ($RunBrowserTests) {
        $env:SFB_BROWSER_TESTS = "1"
    }
    if ($env:PYTHONPATH) {
        $env:PYTHONPATH = "$CfgDir;$RepoRoot;$($env:PYTHONPATH)"
    } else {
        $env:PYTHONPATH = "$CfgDir;$RepoRoot"
    }

    # 7. Validate resolved Django settings + Real TWO-PROCESS Windows lock & SQLite EXCLUSIVE contention proof
    Write-Host "[1/4] Validating isolated settings & running real multi-process Windows lock test..." -ForegroundColor Green
    $PreflightPy = @'
import os, sys, sqlite3, subprocess, msvcrt, django
django.setup()
from django.conf import settings
expected_db = os.path.normcase(os.path.abspath(os.environ["RASTISI_QA_DB_PATH"]))
actual_db = os.path.normcase(os.path.abspath(str(settings.DATABASES["default"]["NAME"])))
assert actual_db == expected_db, f"DB path mismatch: {actual_db} != {expected_db}"
assert os.path.normcase(os.path.abspath(str(settings.MEDIA_ROOT))) == os.path.normcase(os.path.abspath(os.environ["DJANGO_MEDIA_ROOT"])), "MEDIA_ROOT mismatch"
assert os.path.normcase(os.path.abspath(str(settings.PRIVATE_MEDIA_ROOT))) == os.path.normcase(os.path.abspath(os.environ["DJANGO_PRIVATE_MEDIA_ROOT"])), "PRIVATE_MEDIA_ROOT mismatch"
assert getattr(settings, "RASTISI_R4_COMPOSITION_ENABLED", False) is True, "RASTISI_R4_COMPOSITION_ENABLED not enabled"

lock_probe = os.path.join(os.path.dirname(expected_db), "windows_migration_lock_probe.lock")
child_code = (
    "import msvcrt, sys; "
    "fh = open(sys.argv[1], 'r+b'); fh.seek(0); "
    "msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1); "
    "msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1); fh.close(); print('ACQUIRED')"
)
with open(lock_probe, "a+b") as fh:
    fh.seek(0)
    fh.write(b"0")
    fh.flush()
    fh.seek(0)
    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
    try:
        blocked = subprocess.run([sys.executable, "-c", child_code, lock_probe], capture_output=True, text=True)
        assert blocked.returncode != 0, f"Child unexpectedly acquired held lock: {blocked.stdout} {blocked.stderr}"
    finally:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)

released = subprocess.run([sys.executable, "-c", child_code, lock_probe], capture_output=True, text=True)
assert released.returncode == 0 and "ACQUIRED" in released.stdout, f"Child failed after unlock: {released.stderr}"

sql_child = (
    "import sqlite3, sys\n"
    "c = sqlite3.connect(sys.argv[1], timeout=0.05, isolation_level=None)\n"
    "try:\n"
    "    c.execute('BEGIN EXCLUSIVE')\n"
    "    c.execute('COMMIT')\n"
    "    print('SQLITE_LOCK_ACQUIRED')\n"
    "except sqlite3.OperationalError as exc:\n"
    "    msg = str(exc).lower()\n"
    "    if 'locked' in msg or 'busy' in msg:\n"
    "        print('SQLITE_LOCKED_REASON_PROVEN:' + str(exc))\n"
    "        sys.exit(42)\n"
    "    raise\n"
    "finally:\n"
    "    c.close()\n"
)
conn = sqlite3.connect(expected_db, timeout=0.05, isolation_level=None)
conn.execute("CREATE TABLE IF NOT EXISTS _qa_lock_probe (id INTEGER PRIMARY KEY)")
conn.execute("BEGIN EXCLUSIVE")
try:
    sql_blocked = subprocess.run([sys.executable, "-c", sql_child, expected_db], capture_output=True, text=True)
    assert sql_blocked.returncode == 42 and "SQLITE_LOCKED_REASON_PROVEN:" in sql_blocked.stdout, (
        f"Child did not fail specifically with SQLite Database Locked: rc={sql_blocked.returncode} out={sql_blocked.stdout} err={sql_blocked.stderr}"
    )
finally:
    conn.execute("ROLLBACK")
    conn.close()
sql_ok = subprocess.run([sys.executable, "-c", sql_child, expected_db], capture_output=True, text=True)
assert sql_ok.returncode == 0 and "SQLITE_LOCK_ACQUIRED" in sql_ok.stdout, f"Child failed SQLite lock after release: {sql_ok.stderr}"
print("WINDOWS_MULTIPROC_LOCK_PASS")
'@
    # Windows PowerShell 5.1 strips embedded double quotes from native -c arguments.
    # Send the complete ASCII Python source over stdin, preserving quotes and newlines.
    $LockOut = $PreflightPy | & $PythonExe -
    if ($LASTEXITCODE -ne 0 -or ($LockOut -notcontains "WINDOWS_MULTIPROC_LOCK_PASS")) {
        throw "FAIL-CLOSED: اعتبارسنجی تنظیمات ایزوله یا آزمون قفل چندفرایندی ویندوز ناموفق بود: $LockOut"
    }
    Write-Host "      WINDOWS_MULTIPROC_LOCK_PASS" -ForegroundColor Green

    # 8. Run migrations (and verify SQLite sidecars remain reparse-free)
    Write-Host "[2/4] Running Django migrations on isolated SQLite DB..." -ForegroundColor Green
    & $PythonExe manage.py migrate --noinput
    if ($LASTEXITCODE -ne 0) { throw "اجرای migrate با کد خطای $LASTEXITCODE متوقف شد." }

    foreach ($sqliteFile in @($DbPath, ($DbPath + "-wal"), ($DbPath + "-shm"), ($DbPath + "-journal"))) {
        Assert-SafeCanonicalChildPath -RootDir $QaRoot -ChildPath $sqliteFile
    }

    # 9. Deterministic non-superuser seed (2 independent sliders + marked test images)
    Write-Host "[3/4] Seeding deterministic non-superuser QA store with 2 independent sliders..." -ForegroundColor Green
    $SeedArgs = @("scripts\seed_owner_qa_unified.py")
    if ($SeedMissingSamples) { $SeedArgs += "--seed-missing-samples" }
    $SeedJson = & $PythonExe @SeedArgs
    if ($LASTEXITCODE -ne 0) { throw "اجرای seed_owner_qa_unified.py با کد خطای $LASTEXITCODE متوقف شد." }
    $SeedInfo = $SeedJson | ConvertFrom-Json

    if ($RunBrowserTests) {
        Write-Host "[QA] Running Playwright browser verification (SFB_BROWSER_TESTS=1)..." -ForegroundColor Cyan
        & $PythonExe manage.py test apps.storefront_builder.tests.test_universal_media_resize_stabilization --verbosity=2
        if ($LASTEXITCODE -ne 0) { throw "اجرای تست‌های مرورگر با کد خطای $LASTEXITCODE متوقف شد." }
    }

    Write-Host "`n==================================================================" -ForegroundColor Magenta
    Write-Host "  RastiSi Unified Owner QA Ready (RS-HERO + Responsive Media)" -ForegroundColor Magenta
    Write-Host "==================================================================" -ForegroundColor Magenta
    Write-Host "  Storefront Home    : $($SeedInfo.storefront_url)"
    Write-Host "  Admin Login        : $($SeedInfo.admin_login_url)"
    Write-Host "  V4 Design Studio   : $($SeedInfo.studio_v4_url)"
    Write-Host "  Sliders Manager    : $($SeedInfo.sliders_hub_url)"
    Write-Host "  Design History     : $($SeedInfo.history_url)"
    Write-Host "  Merchant Account   : $($SeedInfo.username) / $($SeedInfo.password) (is_superuser=False, role=owner)"
    Write-Host "==================================================================`n" -ForegroundColor Magenta

    Write-Host "[4/4] Starting isolated local Django server on 127.0.0.1:$Port (Ctrl+C to stop)..." -ForegroundColor Green
    & $PythonExe manage.py runserver "127.0.0.1:$Port" --noreload
    if ($LASTEXITCODE -ne 0) { throw "runserver با کد خطای $LASTEXITCODE خاتمه یافت." }
}
finally {
    Pop-Location
    foreach ($k in $TrackedEnvVars) {
        if ($null -ne $SavedEnv[$k]) {
            Set-Item -Path ("Env:" + $k) -Value $SavedEnv[$k]
        } else {
            Remove-Item -Path ("Env:" + $k) -ErrorAction SilentlyContinue
        }
    }
}
