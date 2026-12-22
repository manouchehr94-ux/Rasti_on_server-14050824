[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-fA-F]{40}$')]
    [string]$Commit,
    [string]$Repository = (Join-Path $env:USERPROFILE 'Downloads\rastisi-a01-preview'),
    [string]$Browser,
    [string]$PreviewState,
    [switch]$Offline,
    [switch]$ResetPreview,
    [switch]$Smoke,
    [switch]$MasterStudio,
    [switch]$SeedDemoCatalog
)
if ($SeedDemoCatalog -and !$MasterStudio) { throw 'SeedDemoCatalog requires MasterStudio and the existing A01 preview database.' }
$ErrorActionPreference = 'Stop'
if ($MasterStudio -and ($ResetPreview -or $Smoke)) { throw 'MasterStudio reuses the existing preview data. Omit ResetPreview and Smoke.' }

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments)
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "اجرای $Program با کد $LASTEXITCODE متوقف شد." }
}

$lock = $null
$pushed = $false
$oldLazyFetch = $env:GIT_NO_LAZY_FETCH
try {
    if ($Offline) { $env:GIT_NO_LAZY_FETCH = '1' }
    $Repository = (Resolve-Path -LiteralPath $Repository).Path
    $origin = & git -C $Repository remote get-url origin
    if ($LASTEXITCODE -ne 0 -or $origin -notmatch '^(https://github\.com/|git@github\.com:)manouchehr94-ux/Rasti_on_server-14050824(\.git)?$') {
        throw 'مسیر داده‌شده یک checkout معتبر RastiSi نیست.'
    }
    $Commit = $Commit.ToLowerInvariant()
    $state = Join-Path (Split-Path -Parent $Repository) ((Split-Path -Leaf $Repository) + '-local-preview')
    if ($PreviewState) { $state = (Resolve-Path -LiteralPath $PreviewState).Path }
    if ($MasterStudio -and !(Test-Path -LiteralPath (Join-Path $state 'data\preview.sqlite3') -PathType Leaf)) {
        throw 'The existing preview database was not found. Use the existing repository or specify its -PreviewState directory.'
    }
    New-Item -ItemType Directory -Force -Path $state | Out-Null
    $lock = [IO.File]::Open((Join-Path $state 'preview.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    Write-Host "بررسی نسخهٔ $Commit"
    & git -C $Repository rev-parse --verify --quiet "${Commit}^{commit}" | Out-Null
    if ($LASTEXITCODE -ne 0) {
        if ($Offline) { throw 'این SHA در checkout محلی وجود ندارد. یک بار با اینترنت اجرا کنید.' }
        Write-Host 'دریافت تغییرات Git برای همین نسخه…'
        Invoke-Checked git @('-C', $Repository, 'fetch', '--no-tags', 'origin', $Commit)
    }

    $checkout = Join-Path $state $Commit
    if (Test-Path -LiteralPath $checkout) {
        $candidateRoot = & git -C $checkout rev-parse --show-toplevel 2>$null
        if ($LASTEXITCODE -ne 0 -or !$candidateRoot) {
            Write-Host 'پوشهٔ checkout ناتمام حفظ شد. ادامه در پوشهٔ بازیابی.'
            $checkout = Join-Path $state "$Commit-recovered"
        }
    }
    if (!(Test-Path -LiteralPath $checkout)) {
        Invoke-Checked git @('-C', $Repository, 'worktree', 'add', '--detach', $checkout, $Commit)
    }
    $actual = & git -C $checkout rev-parse HEAD
    if ($LASTEXITCODE -ne 0 -or $actual -ne $Commit) {
        throw "نسخهٔ پیش‌نمایش دقیق نیست یا ایجاد آن ناتمام مانده است. پوشهٔ $checkout را بررسی کنید."
    }
    $modified = & git -C $checkout status --porcelain --untracked-files=all
    if ($LASTEXITCODE -ne 0 -or $modified) { throw "پوشهٔ پیش‌نمایش تغییر محلی دارد. فایل‌ها حفظ شدند: $checkout" }
    $python = Join-Path $Repository '.venv\Scripts\python.exe'
    if (!(Test-Path -LiteralPath $python)) {
        if ($Offline) { throw 'محیط پایتون موجود نیست و حالت آفلاین فعال است.' }
        Write-Host 'بازیابی محیط پایتون موجود…'
        Invoke-Checked py @('-3.12', '-m', 'venv', (Join-Path $Repository '.venv'))
    }
    Push-Location -LiteralPath $checkout
    $pushed = $true
    & $python -m pip --version | Out-Null
    if ($LASTEXITCODE -ne 0) {
        if ($Offline) { throw 'pip در محیط فعلی آماده نیست.' }
        Invoke-Checked $python @('-m', 'ensurepip', '--upgrade')
    }
    Write-Host 'بررسی وابستگی‌های نصب‌شده…'
    & $python 'tools/rasti_preview/local_preview.py' --check-dependencies
    if ($LASTEXITCODE -ne 0) {
        if ($Offline) { throw 'یک یا چند وابستگی محلی ناقص یا ناسازگار است.' }
        Write-Host 'تکمیل وابستگی‌های لازم در همان محیط پایتون…'
        Invoke-Checked $python @('-m', 'pip', '--disable-pip-version-check', 'install', '-r', 'requirements.txt', 'playwright')
        Invoke-Checked $python @('tools/rasti_preview/local_preview.py', '--check-dependencies')
    }

    $arguments = @('tools/rasti_preview/local_preview.py', '--state', $state)
    if ($Browser) { $arguments += @('--browser', (Resolve-Path -LiteralPath $Browser).Path) }
    if ($ResetPreview) { $arguments += '--reset' }
    if ($Smoke) { $arguments += '--smoke' }
    if ($MasterStudio) { $arguments += '--master-studio' }
    if ($SeedDemoCatalog) { $arguments += '--seed-demo-catalog' }
    Invoke-Checked $python $arguments
} catch {
    Write-Error -ErrorAction Continue $_.Exception.Message
    exit 1
} finally {
    if ($pushed) { Pop-Location }
    if ($lock) { $lock.Dispose() }
    $env:GIT_NO_LAZY_FETCH = $oldLazyFetch
}
