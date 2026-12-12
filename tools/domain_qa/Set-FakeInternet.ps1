<#
.SYNOPSIS
  Flip the FAKE DNS / HTTPS answers of the running local preview (see Start-DomainPreview.ps1). Changes only a small JSON file in your TEMP
  folder; sends nothing anywhere.
.PARAMETER Action
  status | txt-on | routing-on | tls-on | all-on | reset
#>
[CmdletBinding()]
param(
    [ValidateSet("status", "txt-on", "routing-on", "tls-on", "all-on", "reset")]
    [string]$Action = "status",
    [string]$PreviewRoot = (Join-Path $env:LOCALAPPDATA "RastiSiDomainPreview")
)
$ErrorActionPreference = "Stop"
$pythonFile = Join-Path $PreviewRoot "python-path.txt"
$srcFile = Join-Path $PreviewRoot "src-path.txt"
if (-not (Test-Path -LiteralPath $pythonFile) -or -not (Test-Path -LiteralPath $srcFile)) {
    throw "The preview has not been prepared yet: run Start-DomainPreview.ps1 first."
}
$python = (Get-Content -LiteralPath $pythonFile -Raw).Trim()
$tool = Join-Path (Get-Content -LiteralPath $srcFile -Raw).Trim() "tools\domain_qa\fake_infra_server.py"

function Invoke-Fake([string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $python $tool @Arguments 2>&1 | Out-Host } finally { $ErrorActionPreference = $previous }
}

switch ($Action) {
    "status"     { Invoke-Fake @("status") }
    "txt-on"     { Invoke-Fake @("set", "txt", "on") }
    "routing-on" { Invoke-Fake @("set", "routing", "on") }
    "tls-on"     { Invoke-Fake @("set", "tls", "on") }
    "all-on"     { Invoke-Fake @("set", "txt", "on"); Invoke-Fake @("set", "routing", "on"); Invoke-Fake @("set", "tls", "on") }
    "reset"      { Invoke-Fake @("reset") }
}
