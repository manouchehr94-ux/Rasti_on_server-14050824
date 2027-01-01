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
    [string]$BundlePath = ""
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
    & $Python $PyTool --root $Root sync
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
Write-Host "1) Get latest MAIN and send verified release to website"
Write-Host "2) Download MAIN only (no server token)"
Write-Host "3) Upload an existing .rastirelease.zip bundle (resumable)"
Write-Host "4) Settings (one-time setup)"
Write-Host "5) Check server active SHA vs latest GitHub main""
Write-Host "Q) Quit"
$choice = Read-Host "Select option"

switch ($choice) {
    "1" { & $Python $PyTool --root $Root sync }
    "2" { & $Python $PyTool --root $Root download-main }
    "5" { & $Python $PyTool --root $Root status }
    "3" {
        $b = Read-Host "Path to .rastirelease.zip"
        & $Python $PyTool --root $Root upload-bundle --bundle $b
    }
    "4" {
        $url = Read-Host "Ops Center URL (e.g. https://admin.rastisi.ir)"
        $rid = Read-Host "Pinned numeric GitHub Repository ID (e.g. 1458492043)"
        $slug = Read-Host "Current GitHub repo slug (owner/name)"
        $trust = Read-Host "Path to verified public trust policy directory"
        & $Python $PyTool --root $Root init-profile --server-url $url --repo-id $rid --repo-slug $slug --trust-dir $trust
    }
    default { Write-Host "Bye." }
}
