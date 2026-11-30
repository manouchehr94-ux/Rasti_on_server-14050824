# PowerShell 5.1 or later. Run from a fresh PowerShell process.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[a-f0-9]{40}$')]
    [string]$Commit,
    [ValidateRange(1024, 65535)]
    [int]$Port = 8765
)

$ErrorActionPreference = 'Stop'
$repo = 'https://github.com/manouchehr94-ux/Rasti_on_server-14050824.git'
$branch = 'codex/rastisi-premium-icons-v3'
$root = Join-Path ([IO.Path]::GetTempPath()) ('RastiSi-icons-' + [Guid]::NewGuid().ToString('N'))

function Invoke-Checked([string]$Executable, [string[]]$Arguments) {
    & $Executable @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Executable exited with code $LASTEXITCODE." }
}

Get-Command git, py -ErrorAction Stop | Out-Null
Invoke-Checked 'py' @('-3.12', '--version')
$previous = @{}
Get-ChildItem Env: | Where-Object {
    $_.Name -match '^(DJANGO_|RASTISI_|PAYMENT|SMS_|AWS_|ALTCHA_|REDIS_|EMAIL_|DATABASE_URL$|PYTHONPATH$|PYTHONHOME$)'
} | ForEach-Object {
    $previous[$_.Name] = $_.Value
    Remove-Item -LiteralPath ('Env:' + $_.Name)
}
Push-Location
try {
    $env:DJANGO_DEBUG = 'True'
    Invoke-Checked 'git' @('clone', '--single-branch', '--branch', $branch, $repo, $root)
    Set-Location -LiteralPath $root
    Invoke-Checked 'git' @('merge-base', '--is-ancestor', $Commit, ('origin/' + $branch))
    Invoke-Checked 'git' @('checkout', '--detach', $Commit)

    Invoke-Checked 'py' @('-3.12', '-m', 'venv', '.venv')
    $python = Join-Path $root '.venv\Scripts\python.exe'
    Invoke-Checked $python @('-m', 'pip', '--disable-pip-version-check', 'install', '-r', 'requirements.txt')
    Invoke-Checked $python @('manage.py', 'migrate', '--noinput')
    Invoke-Checked $python @('manage.py', 'ensure_industry_registry', '--apply')
    Invoke-Checked $python @('manage.py', 'seed_shop')
    $setup = @'
from django.contrib.auth import get_user_model
from django.utils import timezone
from apps.stores.models import Store, StoreDomain, StoreMembership
import secrets

store = Store.objects.get(slug="akhlaghi")
store.admin_subdomain = "icon-merchant"
store.save(update_fields=["admin_subdomain"])
StoreDomain.objects.update_or_create(
    hostname="icon-shop.rastisi.localhost",
    defaults={"store": store, "verification_status": "verified", "verified_at": timezone.now()},
)
password = secrets.token_urlsafe(20)
owner = get_user_model().objects.create_superuser("preview-owner", "preview-owner@example.invalid", password)
StoreMembership.objects.create(
    store=store, user=owner, role=StoreMembership.Role.OWNER,
    status=StoreMembership.MembershipStatus.ACTIVE, accepted_at=timezone.now(),
)
print("Temporary preview login:", owner.username, password)
'@
    $setup | & $python manage.py shell
    if ($LASTEXITCODE -ne 0) { throw "Preview owner setup exited with code $LASTEXITCODE." }
    Write-Host "Checkout, SQLite and synthetic media: $root"
    Write-Host "Public site: http://rastisi.localhost:$Port/"
    Write-Host "Platform admin: http://platformadmins.rastisi.localhost:$Port/"
    Write-Host "Merchant: http://icon-merchant.rastisi.localhost:$Port/admin-portal/"
    Write-Host "Storefront: http://icon-shop.rastisi.localhost:$Port/"
    Write-Host 'Press Ctrl+C to stop. Hosts must resolve locally to 127.0.0.1.'
    Invoke-Checked $python @('manage.py', 'runserver', ('127.0.0.1:' + $Port), '--noreload')
}
finally {
    Pop-Location
    Remove-Item Env:DJANGO_DEBUG -ErrorAction SilentlyContinue
    foreach ($name in $previous.Keys) { Set-Item -LiteralPath ('Env:' + $name) -Value $previous[$name] }
}
