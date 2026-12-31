#Requires -Version 5.1
<#
.SYNOPSIS
    RastiSi Portable Release Sync — Interactive Windows Launcher.
.DESCRIPTION
    Provides a click-to-run interface over tools\portable_release\rastisi_portable_sync.py
    using fixed workspace C:\RastiSi\ (configurable via -Root). Never stores GitHub or
    upload tokens on disk.
#>
[CmdletBinding()]
param(
    [string]$Root = "C:\RastiSi",
    [ValidateSet("menu", "sync", "status", "upload")]
    [string]$Action = "menu",
    [string]$BundlePath = "",
    [switch]$FreshCI
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PyTool = Join-Path $ScriptDir "rastisi_portable_sync.py"
if (-not (Test-Path $PyTool)) {
    throw "rastisi_portable_sync.py not found at $PyTool"
}

$Python = (Get-Command python -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source)
if (-not $Python) { $Python = (Get-Command py -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source) }
if (-not $Python) { throw "Python 3.12+ is required on PATH." }

if ($Action -eq "sync") {
    if ($FreshCI) { & $Python $PyTool --root $Root sync --fresh-ci }
    else { & $Python $PyTool --root $Root sync }
    exit $LASTEXITCODE
}

if ($Action -eq "status") {
    & $Python $PyTool --root $Root status
    exit $LASTEXITCODE
}

if ($Action -eq "upload") {
    if (-not $BundlePath) { throw "Provide -BundlePath to upload a .rastirelease.zip file." }
    & $Python $PyTool --root $Root upload-bundle --bundle $BundlePath
    exit $LASTEXITCODE
}

Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  RastiSi Portable Release Launcher" -ForegroundColor Cyan
Write-Host "  Workspace: $Root"
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "1) Full Sync: Fetch main -> Reuse verified bundle or run FULL CI -> Download -> Verify -> Resumable Upload -> Candidate Link"
Write-Host "2) Check server active SHA vs latest GitHub main"
Write-Host "3) Upload an existing .rastirelease.zip bundle (resumable)"
Write-Host "4) Initialize/update profile.json"
Write-Host "5) Force fresh FULL CI (do not reuse evidence)"
Write-Host "Q) Quit"
$choice = Read-Host "Select option"

switch ($choice) {
    "1" { & $Python $PyTool --root $Root sync }
    "2" { & $Python $PyTool --root $Root status }
    "3" {
        $b = Read-Host "Path to .rastirelease.zip"
        & $Python $PyTool --root $Root upload-bundle --bundle $b
    }
    "5" { & $Python $PyTool --root $Root sync --fresh-ci }
    "4" {
        $url = Read-Host "Ops Center URL (e.g. https://admin.rastisi.ir)"
        $rid = Read-Host "Pinned numeric GitHub Repository ID (e.g. 1458492043)"
        $slug = Read-Host "Current GitHub repo slug (owner/name)"
        $trust = Read-Host "Path to verified public trust policy directory"
        & $Python $PyTool --root $Root init-profile --server-url $url --repo-id $rid --repo-slug $slug --trust-dir $trust
    }
    default { Write-Host "Bye." }
}
